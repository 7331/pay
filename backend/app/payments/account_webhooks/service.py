"""An account's webhook for its own server, signed per Standard Webhooks
(https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md), and its Discord channel
webhook. Changing either needs a fresh passkey check, so a stolen session cannot read payment news. A Discord webhook's
URL is never shown or logged, and one belongs to one account, because Discord's rate limits count per webhook."""

import base64
from datetime import UTC, datetime
from http import HTTPStatus
import math
import re
import secrets
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from pydantic_core import to_json
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.rate_limit.limiter import RateLimiter
from app.payments.account_events.enums import AccountEventType
from app.payments.account_events.models import ClaimedAccountEvent
from app.payments.account_webhooks.discord_messages import DISCORD_TEST_MESSAGE_EVENT_TYPE, DiscordMessageBuilder
from app.payments.account_webhooks.enums import (
    AccountDiscordWebhookStatus,
    AccountWebhookErrorCode,
    AccountWebhookFailureReason,
    AccountWebhookReceiverKind,
    WebhookTestEventType,
)
from app.payments.account_webhooks.models import (
    AccountDiscordWebhookResponse,
    AccountWebhookDeliveryResponse,
    AccountWebhookResponse,
    ChangedAccountWebhookResponse,
    DiscordWebhookAddress,
)
from app.payments.account_webhooks.repository import AccountWebhookRepository
from app.payments.account_webhooks.sample_webhook_events import SampleWebhookEventBuilder
from app.payments.account_webhooks.tables import AccountWebhookDelivery
from app.payments.account_webhooks.webhook_url_checker import WebhookURLChecker
from app.payments.accounts.enums import ChallengePurpose
from app.payments.accounts.models import AccountAccess
from app.payments.accounts.service import AccountService
from app.payments.chains.service import ChainsService
from app.payments.invoices.configuration import InvoiceConfigurationReader, InvoiceSettings
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import generate_public_id
from app.shared.sealed_bytes_cipher import SealedBytesCipher

logger = structlog.get_logger(__name__)

# An invoice callback's stored message id: the prefix and the account event's public id (unique beside the webhook's
# own row).
INVOICE_CALLBACK_MESSAGE_ID_PREFIX = "callback_"
DISCORD_MESSAGE_ID_PREFIX = "discord_"
# A test message's webhook-id starts with it (the docs promise that marker); the rest is random, as a public id.
TEST_MESSAGE_ID_PREFIX = "test_"
LISTED_DELIVERY_COUNT = 20
DISCORD_WEBHOOK_ID_UNIQUE_INDEX = "uq_account_discord_webhooks_discord_webhook_id"
DISCORD_WEBHOOK_CHANGES_PER_DAY = 10
SECONDS_PER_DAY = 86400
DISCORD_WEBHOOK_HOSTS = frozenset({"discord.com", "ptb.discord.com", "canary.discord.com", "discordapp.com"})
# A snowflake is a 64-bit integer written in decimal (reference.mdx, "Snowflakes"); a webhook token is URL-safe text
# (68 characters of [A-Za-z0-9_-] in the URLs Discord hands out today, 100 hex digits in older ones).
DISCORD_WEBHOOK_PATH_PATTERN = re.compile(
    r"/api(?:/v[0-9]{1,2})?/webhooks/(?P<webhook_id>[0-9]{15,20})/(?P<webhook_token>[A-Za-z0-9_-]{20,200})/?"
)
DISCORD_SNOWFLAKE_PATTERN = re.compile(r"[0-9]{15,20}")
WEBHOOK_SECRET_PREFIX = "whsec_"  # noqa: S105  # the format prefix, not a secret
# Standard Webhooks: symmetric secrets of 24 to 64 bytes, base64 after `whsec_`
# (https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md).
WEBHOOK_SECRET_BYTES = 32
WEBHOOK_SECRET_ENCRYPTION_KEY_INFO = b"pay-7331 account webhook secret encryption v1"
DISCORD_WEBHOOK_TOKEN_ENCRYPTION_KEY_INFO = b"pay-7331 account discord webhook token encryption v1"


def generate_webhook_secret() -> SecretStr:
    return SecretStr(WEBHOOK_SECRET_PREFIX + base64.b64encode(secrets.token_bytes(WEBHOOK_SECRET_BYTES)).decode())


def derive_webhook_sealing_key(invoice_salt_seed: SecretStr, *, encryption_key_info: bytes) -> bytes:
    return SealedBytesCipher().derive_sealing_key(invoice_salt_seed, info=encryption_key_info)


def seal_webhook_secret(webhook_secret: SecretStr, *, account_id: int, encryption_key: bytes) -> bytes:
    return SealedBytesCipher().seal_bytes(
        webhook_secret.get_secret_value().encode(),
        associated_data=str(account_id).encode(),
        encryption_key=encryption_key,
    )


def open_webhook_secret(sealed_secret: bytes, *, account_id: int, encryption_key: bytes) -> SecretStr | None:
    """None when the secret does not open under this seed."""
    opened_secret = SealedBytesCipher().open_sealed_bytes(
        sealed_secret, associated_data=str(account_id).encode(), encryption_key=encryption_key
    )
    return SecretStr(opened_secret.decode()) if opened_secret is not None else None


class AccountWebhookService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        public_base_url: str,
        chains_service: ChainsService,
        invoice_settings: InvoiceSettings,
        allow_private_hosts: bool,
    ) -> None:
        self.public_base_url = public_base_url
        self.chains_service = chains_service
        # Operator alerts go to this account.
        self.operator_alert_account_id = InvoiceConfigurationReader().find_operator_alert_account_id(invoice_settings)
        self.repository = AccountWebhookRepository(session=session)
        self.account_service = AccountService(session, public_base_url=public_base_url, chains_service=chains_service)
        self.invoice_salt_seed = invoice_settings.invoice_salt_seed
        self.webhook_url_checker = WebhookURLChecker(allow_private_hosts=allow_private_hosts)
        self.discord_message_builder = DiscordMessageBuilder()

    async def find_operator_alert_repeat_hours(self, account_id: int) -> int | None:
        """None: no Discord webhook, or one Discord deleted, so alerts are not repeated."""
        return await self.repository.find_operator_alert_repeat_hours(account_id)

    async def read_account_webhook(self, account_id: int) -> AccountWebhookResponse:
        endpoint = await self.repository.find_endpoint(account_id)
        return AccountWebhookResponse(
            url=endpoint.url if endpoint is not None else None,
            disabled_at=endpoint.disabled_at if endpoint is not None else None,
            latest_deliveries=[
                self.present_delivery(delivery)
                for delivery in await self.repository.list_latest_account_deliveries(
                    account_id, receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK, limit=LISTED_DELIVERY_COUNT
                )
            ],
        )

    async def read_changed_account_webhook(
        self, account_id: int, *, new_secret: str | None
    ) -> ChangedAccountWebhookResponse:
        """The webhook after a change, with ``new_secret`` only in the answer that made it (the first set, a
        rotation)."""
        webhook = await self.read_account_webhook(account_id)
        return ChangedAccountWebhookResponse(
            url=webhook.url,
            disabled_at=webhook.disabled_at,
            latest_deliveries=webhook.latest_deliveries,
            secret=new_secret,
        )

    async def create_change_options(self, account_access: AccountAccess) -> dict[str, JsonValue]:
        return await self.account_service.create_fresh_passkey_check_options(
            account_access, purpose=ChallengePurpose.CHANGE_WEBHOOK
        )

    async def verify_change(self, account_access: AccountAccess, *, credential_json: dict[str, JsonValue]) -> None:
        await self.account_service.verify_fresh_passkey_check(
            account_access, purpose=ChallengePurpose.CHANGE_WEBHOOK, credential_json=credential_json
        )

    async def set_account_webhook(
        self, account_access: AccountAccess, *, url: str, credential_json: dict[str, JsonValue]
    ) -> ChangedAccountWebhookResponse:
        """Sets the URL once the passkey check verifies (turning a webhook a 410 disabled back on); the first set
        answers the new secret, once."""
        self.webhook_url_checker.split_webhook_url(url)
        await self.verify_change(account_access, credential_json=credential_json)
        account_id = account_access.account_id
        new_secret = None
        if await self.repository.find_endpoint(account_id) is None:
            new_secret = generate_webhook_secret()
            encryption_key = derive_webhook_sealing_key(
                self.invoice_salt_seed, encryption_key_info=WEBHOOK_SECRET_ENCRYPTION_KEY_INFO
            )
            await self.repository.insert_endpoint(
                account_id,
                url=url,
                encrypted_secret=seal_webhook_secret(new_secret, account_id=account_id, encryption_key=encryption_key),
            )
        else:
            await self.repository.update_endpoint(account_id, url=url)
        logger.info(
            "Account webhook URL set after a fresh passkey check",
            account_id=account_id,
            new_secret=new_secret is not None,
        )
        return await self.read_changed_account_webhook(
            account_id, new_secret=new_secret.get_secret_value() if new_secret else None
        )

    async def rotate_account_webhook_secret(
        self, account_access: AccountAccess, *, credential_json: dict[str, JsonValue]
    ) -> ChangedAccountWebhookResponse:
        """A new secret at once (the old one stops signing), answered once."""
        account_id = account_access.account_id
        # Before the passkey check, which uses its challenge up for good.
        if await self.repository.find_endpoint(account_id) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_NOT_SET)
        await self.verify_change(account_access, credential_json=credential_json)
        if await self.repository.find_endpoint(account_id) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_NOT_SET)
        new_secret = generate_webhook_secret()
        encryption_key = derive_webhook_sealing_key(
            self.invoice_salt_seed, encryption_key_info=WEBHOOK_SECRET_ENCRYPTION_KEY_INFO
        )
        await self.repository.update_endpoint(
            account_id,
            encrypted_secret=seal_webhook_secret(new_secret, account_id=account_id, encryption_key=encryption_key),
        )
        logger.info("Account webhook secret rotated after a fresh passkey check", account_id=account_id)
        return await self.read_changed_account_webhook(account_id, new_secret=new_secret.get_secret_value())

    async def remove_account_webhook(self, account_access: AccountAccess) -> None:
        """The URL and its secret go; so do the pending deliveries signed with it, invoice callbacks included."""
        account_id = account_access.account_id
        if not await self.repository.delete_endpoint(account_id):
            return
        await self.repository.fail_pending_account_deliveries(
            account_id,
            receiver_kinds=[AccountWebhookReceiverKind.STANDARD_WEBHOOK, AccountWebhookReceiverKind.INVOICE_CALLBACK],
            reason=AccountWebhookFailureReason.NO_WEBHOOK,
        )
        logger.info("Account webhook removed; its pending deliveries failed", account_id=account_id)

    async def disable_after_receiver_gone(self, account_id: int, *, url: str, disabled_at: datetime) -> None:
        """The receiver at ``url`` answered 410 Gone: disable the webhook and fail its pending deliveries. Nothing when
        the account has another URL since, or it is disabled already."""
        if not await self.repository.disable_endpoint(account_id, url=url, disabled_at=disabled_at):
            return
        await self.repository.fail_pending_account_deliveries(
            account_id,
            receiver_kinds=[AccountWebhookReceiverKind.STANDARD_WEBHOOK],
            reason=AccountWebhookFailureReason.RECEIVER_GONE,
        )
        logger.warning(
            "The webhook receiver answered 410 Gone: the account's webhook is disabled; its pending deliveries failed",
            account_id=account_id,
        )

    async def check_invoice_callback_url(self, callback_url: str, *, account_id: int) -> None:
        """An invoice's ``callback_url``: the webhook URL's rules (https, no user info or fragment, no address off the
        public internet), and an account webhook whose secret signs it."""
        self.webhook_url_checker.split_webhook_url(callback_url)
        if await self.repository.find_endpoint(account_id) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CALLBACK_URL_NEEDS_WEBHOOK)

    async def raise_unless_webhook_is_sendable(self, account_id: int) -> None:
        """A test event or resend needs a webhook that a 410 has not disabled."""
        if (endpoint := await self.repository.find_endpoint(account_id)) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_NOT_SET)
        if endpoint.disabled_at is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_DISABLED)

    def present_delivery(self, delivery: AccountWebhookDelivery) -> AccountWebhookDeliveryResponse:
        return AccountWebhookDeliveryResponse(
            id=delivery.public_id,
            webhook_id=delivery.webhook_message_id,
            event_type=delivery.event_type,
            status=delivery.status,
            attempt_count=delivery.attempt_count,
            next_attempt_at=delivery.next_attempt_at,
            last_response_status=delivery.last_response_status,
            last_failure_reason=delivery.last_failure_reason,
            created_at=delivery.created_at,
        )

    async def queue_test_event(
        self,
        account_id: int,
        *,
        receiver_kind: AccountWebhookReceiverKind,
        webhook_message_id_prefix: str,
        event_type: str,
        body: str,
        due_at: datetime,
    ) -> AccountWebhookDeliveryResponse:
        delivery = await self.repository.insert_delivery(
            account_id,
            receiver_kind=receiver_kind,
            account_event_id=None,
            webhook_message_id=generate_public_id(webhook_message_id_prefix),
            event_type=event_type,
            body=body,
            due_at=due_at,
        )
        if delivery is None:
            raise RuntimeError("a fresh test message id collided")
        self.log_delivery_queued(delivery, cause="test")
        return self.present_delivery(delivery)

    async def queue_event(
        self,
        account_event: ClaimedAccountEvent,
        *,
        receiver_kind: AccountWebhookReceiverKind,
        webhook_message_id_prefix: str,
        body: str,
        due_at: datetime,
        cause: str,
        receiver_url: str | None = None,
    ) -> None:
        """Queues the event for one receiver; nothing when it is queued there already."""
        if delivery := await self.repository.insert_delivery(
            account_event.account_id,
            receiver_kind=receiver_kind,
            account_event_id=account_event.account_event_id,
            webhook_message_id=f"{webhook_message_id_prefix}{account_event.account_event_response.id}",
            event_type=account_event.account_event_response.type,
            body=body,
            due_at=due_at,
            receiver_url=receiver_url,
        ):
            self.log_delivery_queued(delivery, cause=cause)

    def log_delivery_queued(self, delivery: AccountWebhookDelivery, *, cause: str) -> None:
        logger.info(
            "A webhook delivery was queued",
            account_id=delivery.account_id,
            delivery_id=delivery.id,
            event_type=delivery.event_type,
            cause=cause,
        )

    async def queue_test_delivery(
        self, account_access: AccountAccess, *, event_type: WebhookTestEventType
    ) -> AccountWebhookDeliveryResponse:
        """``webhook.test`` with a message, or a sample invoice or customer address in the state ``event_type``
        leaves one in, signed like a real event and marked as a test (sample_webhook_events.py)."""
        await self.raise_unless_webhook_is_sendable(account_access.account_id)
        now = datetime.now(UTC)
        data = SampleWebhookEventBuilder(
            chains_service=self.chains_service,
            public_base_url=self.public_base_url,
            destination_address=account_access.payout_address,
        ).build_sample_event_data(event_type, now=now)
        return await self.queue_test_event(
            account_access.account_id,
            receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK,
            webhook_message_id_prefix=TEST_MESSAGE_ID_PREFIX,
            event_type=event_type,
            body=self.build_webhook_body(event_type, occurred_at=now, data=data, is_test=True),
            due_at=now,
        )

    async def resend_delivery(
        self, account_access: AccountAccess, *, delivery_public_id: str
    ) -> AccountWebhookDeliveryResponse:
        """Due now with the same ``webhook-id`` and body; the retry schedule starts over."""
        await self.raise_unless_webhook_is_sendable(account_access.account_id)
        delivery = await self.repository.requeue_account_delivery(
            delivery_public_id,
            account_id=account_access.account_id,
            receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK,
            due_at=datetime.now(UTC),
        )
        if delivery is None:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=AccountWebhookErrorCode.WEBHOOK_DELIVERY_NOT_FOUND
            )
        self.log_delivery_queued(delivery, cause="resend")
        return self.present_delivery(delivery)

    async def queue_webhook_deliveries(self, account_events: list[ClaimedAccountEvent]) -> None:
        """Queues each event the webhook sends (the same rule an API token reads events by) whose account set its
        webhook before it and no 410 disabled it (the endpoint rows locked for share, so a disabling waits and then
        fails these too); ``account.*`` and ``operator.alert`` are not part of the webhook's contract. An invoice event
        also goes to its invoice's ``callback_url``, if it has one."""
        webhook_events = [account_event for account_event in account_events if account_event.is_webhook_event]
        endpoints_by_account_id = {
            endpoint.account_id: endpoint
            for endpoint in await self.repository.list_endpoints_of_accounts(
                sorted({webhook_event.account_id for webhook_event in webhook_events}), lock_for_share=True
            )
        }
        now = datetime.now(UTC)
        for webhook_event in webhook_events:
            if (endpoint := endpoints_by_account_id.get(webhook_event.account_id)) is None:
                continue
            await self.queue_invoice_callback(webhook_event, now=now)
            if (
                endpoint.disabled_at is not None
                or webhook_event.account_event_response.created_at < endpoint.created_at
            ):
                continue
            await self.queue_event(
                webhook_event,
                receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK,
                webhook_message_id_prefix="",
                body=self.build_event_webhook_body(webhook_event),
                due_at=now,
                cause="event",
            )

    async def queue_invoice_callback(self, webhook_event: ClaimedAccountEvent, *, now: datetime) -> None:
        """Queues the event to its invoice's ``callback_url`` when the invoice has one (read from the event's invoice
        view, so the URL is the one the invoice was made with)."""
        if webhook_event.account_event_response.invoice_id is None:
            return
        match webhook_event.account_event_response.data:
            case {"invoice": {"callback_url": str() as callback_url}} if callback_url:
                await self.queue_event(
                    webhook_event,
                    receiver_kind=AccountWebhookReceiverKind.INVOICE_CALLBACK,
                    webhook_message_id_prefix=INVOICE_CALLBACK_MESSAGE_ID_PREFIX,
                    body=self.build_event_webhook_body(webhook_event),
                    due_at=now,
                    cause="invoice_callback",
                    receiver_url=callback_url,
                )

    def build_event_webhook_body(self, webhook_event: ClaimedAccountEvent) -> str:
        account_event = webhook_event.account_event_response
        return self.build_webhook_body(
            account_event.type, occurred_at=account_event.created_at, data=account_event.data
        )

    def build_webhook_body(
        self, event_type: str, *, occurred_at: datetime, data: JsonValue, is_test: bool = False
    ) -> str:
        """Compact JSON, UTF-8, keys in the spec's order; a test adds ``"is_test": true`` (a real event has no
        ``is_test`` key)."""
        body: dict[str, JsonValue] = {
            "type": event_type,
            "timestamp": occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "data": data,
        }
        if is_test:
            body["is_test"] = True
        return self.write_compact_json(body)

    def write_compact_json(self, value: JsonValue) -> str:
        """No spaces, no ``\\u`` escapes for non-ASCII text, and a number with a fraction as Python writes it: an
        invoice's metadata may hold one, and receivers have always been sent ``1e-05``, which ``to_json`` writes
        ``1e-5``."""
        match value:
            case dict():
                members = (f"{to_json(key).decode()}:{self.write_compact_json(item)}" for key, item in value.items())
                return f"{{{','.join(members)}}}"
            case list():
                return f"[{','.join(self.write_compact_json(item) for item in value)}]"
            case float() if math.isfinite(value):
                return repr(value)
            case _:
                return to_json(value, inf_nan_mode="constants").decode()

    async def read_account_discord_webhook(self, account_id: int) -> AccountDiscordWebhookResponse:
        if (discord_webhook := await self.repository.find_discord_webhook(account_id)) is None:
            return AccountDiscordWebhookResponse(
                discord_webhook_id=None, status=None, deleted_in_discord_at=None, latest_message=None
            )
        latest_messages = await self.repository.list_latest_account_deliveries(
            account_id, receiver_kind=AccountWebhookReceiverKind.DISCORD, limit=1
        )
        operator_alert_repeat_hours = (
            discord_webhook.operator_alert_repeat_hours if self.is_operator_account(account_id) else None
        )
        return AccountDiscordWebhookResponse(
            discord_webhook_id=discord_webhook.discord_webhook_id,
            discord_thread_id=discord_webhook.discord_thread_id,
            status=(
                AccountDiscordWebhookStatus.DELETED_IN_DISCORD
                if discord_webhook.deleted_in_discord_at is not None
                else AccountDiscordWebhookStatus.ACTIVE
            ),
            deleted_in_discord_at=discord_webhook.deleted_in_discord_at,
            latest_message=self.present_delivery(latest_messages[0]) if latest_messages else None,
            operator_alert_repeat_hours=operator_alert_repeat_hours,
        )

    def is_operator_account(self, account_id: int) -> bool:
        """Whether operator alerts go to this account: the first of ``PAY_OPERATOR_ACCOUNT_IDS``. ``account_id`` is a
        signed-in account's, so it exists."""
        return account_id == self.operator_alert_account_id

    async def set_operator_alert_repeat_hours(
        self, account_access: AccountAccess, *, repeat_hours: int
    ) -> AccountDiscordWebhookResponse:
        account_id = account_access.account_id
        if not self.is_operator_account(account_id):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.NOT_OPERATOR_ACCOUNT)
        if not await self.repository.update_operator_alert_repeat_hours(account_id, repeat_hours=repeat_hours):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_NOT_SET
            )
        logger.info("Operator account's alert reminder cadence set", account_id=account_id, repeat_hours=repeat_hours)
        return await self.read_account_discord_webhook(account_id)

    async def create_discord_change_options(self, account_access: AccountAccess) -> dict[str, JsonValue]:
        return await self.account_service.create_fresh_passkey_check_options(
            account_access, purpose=ChallengePurpose.CHANGE_DISCORD_WEBHOOK
        )

    async def set_account_discord_webhook(
        self,
        account_access: AccountAccess,
        *,
        url: str,
        credential_json: dict[str, JsonValue],
        rate_limiter: RateLimiter,
    ) -> AccountDiscordWebhookResponse:
        """Checks the URL, then the passkey, and only then counts the change toward the day's, so a failed attempt
        spends none. Keeps the webhook's id and sealed token; 400 when another account has that webhook. Replacing
        another one makes the account's held messages due now (repository.py)."""
        discord_webhook_address = self.parse_discord_webhook_url(url)
        await self.account_service.verify_fresh_passkey_check(
            account_access, purpose=ChallengePurpose.CHANGE_DISCORD_WEBHOOK, credential_json=credential_json
        )
        if retry_after_seconds := await rate_limiter.seconds_until_admitted(
            f"discord_webhook_change:{account_access.account_id}",
            limit=DISCORD_WEBHOOK_CHANGES_PER_DAY,
            window_seconds=SECONDS_PER_DAY,
        ):
            raise HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail=RequestErrorCode.TOO_MANY_DISCORD_WEBHOOK_CHANGES,
                headers={"Retry-After": str(retry_after_seconds)},
            )
        account_id = account_access.account_id
        # Same-account changes are serialized by the account row the passkey check locked.
        replaced_discord_webhook_id = await self.repository.find_discord_webhook_id(account_id)
        discord_encryption_key = derive_webhook_sealing_key(
            self.invoice_salt_seed, encryption_key_info=DISCORD_WEBHOOK_TOKEN_ENCRYPTION_KEY_INFO
        )
        try:
            await self.repository.upsert_discord_webhook(
                account_id,
                discord_webhook_id=discord_webhook_address.discord_webhook_id,
                encrypted_discord_webhook_token=seal_webhook_secret(
                    discord_webhook_address.discord_webhook_token,
                    account_id=account_id,
                    encryption_key=discord_encryption_key,
                ),
                discord_thread_id=discord_webhook_address.discord_thread_id,
            )
        except IntegrityError as conflict:
            if DISCORD_WEBHOOK_ID_UNIQUE_INDEX not in str(conflict.orig):
                raise
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_IN_USE
            ) from conflict
        if (
            replaced_discord_webhook_id is not None
            and replaced_discord_webhook_id != discord_webhook_address.discord_webhook_id
        ):
            await self.repository.make_held_discord_deliveries_due_now(account_id)
        logger.info("Account Discord webhook set after a fresh passkey check", account_id=account_id)
        return await self.read_account_discord_webhook(account_id)

    async def remove_account_discord_webhook(self, account_access: AccountAccess) -> None:
        account_id = account_access.account_id
        if not await self.repository.delete_discord_webhook(account_id):
            return
        await self.repository.fail_pending_account_deliveries(
            account_id,
            receiver_kinds=[AccountWebhookReceiverKind.DISCORD],
            reason=AccountWebhookFailureReason.NO_WEBHOOK,
        )
        logger.info("Account Discord webhook removed; its pending messages failed", account_id=account_id)

    def read_discord_thread_id(self, query: str) -> str | None:
        """The ``thread_id`` of a pasted URL's query, the only parameter accepted (once, a snowflake); None for no
        query."""
        if not query:
            return None
        match parse_qsl(query, keep_blank_values=True, strict_parsing=True):
            case [("thread_id", discord_thread_id)] if DISCORD_SNOWFLAKE_PATTERN.fullmatch(discord_thread_id):
                return discord_thread_id
            case _:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
                )

    def parse_discord_webhook_url(self, discord_webhook_url: str) -> DiscordWebhookAddress:
        """The webhook's id, token and thread id (if any), or 400 ``discord_webhook_url_invalid``."""
        try:
            url_parts = urlsplit(discord_webhook_url.strip())
            hostname = url_parts.hostname
            port = url_parts.port
            discord_thread_id = self.read_discord_thread_id(url_parts.query)
        except ValueError as parse_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            ) from parse_error
        if (
            url_parts.scheme != "https"
            or hostname not in DISCORD_WEBHOOK_HOSTS
            or port not in {None, 443}
            or url_parts.username is not None
            or url_parts.password is not None
            or url_parts.fragment
            or (path_match := DISCORD_WEBHOOK_PATH_PATTERN.fullmatch(url_parts.path)) is None
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            )
        return DiscordWebhookAddress(
            discord_webhook_id=path_match.group("webhook_id"),
            discord_webhook_token=SecretStr(path_match.group("webhook_token")),
            discord_thread_id=discord_thread_id,
        )

    async def queue_test_message(self, account_access: AccountAccess) -> AccountWebhookDeliveryResponse:
        account_id = account_access.account_id
        # Locked for share, as queuing does: a removal committing meanwhile would otherwise leave this pending forever.
        match await self.repository.list_discord_webhooks_of_accounts([account_id], lock_for_share=True):
            case [discord_webhook] if discord_webhook.deleted_in_discord_at is None:
                pass
            case _:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_NOT_SET
                )
        return await self.queue_test_event(
            account_id,
            receiver_kind=AccountWebhookReceiverKind.DISCORD,
            webhook_message_id_prefix=f"{DISCORD_MESSAGE_ID_PREFIX}{TEST_MESSAGE_ID_PREFIX}",
            event_type=DISCORD_TEST_MESSAGE_EVENT_TYPE,
            body=self.discord_message_builder.build_discord_test_message_body(),
            due_at=datetime.now(UTC),
        )

    async def queue_discord_messages(self, account_events: list[ClaimedAccountEvent]) -> None:
        """Queues each invoice event and operator alert whose account has a Discord webhook set before it and not
        deleted in Discord; other account events (``account.payout_address_changed``) are not sent."""
        sent_account_events = [
            account_event
            for account_event in account_events
            if account_event.account_event_response.invoice_id is not None
            or account_event.account_event_response.type == AccountEventType.OPERATOR_ALERT
        ]
        discord_webhooks_by_account_id = {
            discord_webhook.account_id: discord_webhook
            for discord_webhook in await self.repository.list_discord_webhooks_of_accounts(
                sorted({account_event.account_id for account_event in sent_account_events}), lock_for_share=True
            )
        }
        now = datetime.now(UTC)
        for account_event in sent_account_events:
            if (
                (discord_webhook := discord_webhooks_by_account_id.get(account_event.account_id)) is None
                or discord_webhook.deleted_in_discord_at is not None
                or account_event.account_event_response.created_at < discord_webhook.created_at
            ):
                continue
            content = (
                self.discord_message_builder.build_discord_operator_alert_content(
                    account_event.account_event_response,
                    repeat_hours=discord_webhook.operator_alert_repeat_hours,
                    activity_url=f"{self.public_base_url}/activity",
                )
                if account_event.account_event_response.type == AccountEventType.OPERATOR_ALERT
                else self.discord_message_builder.build_discord_invoice_event_content(
                    account_event.account_event_response
                )
            )
            await self.queue_event(
                account_event,
                receiver_kind=AccountWebhookReceiverKind.DISCORD,
                webhook_message_id_prefix=DISCORD_MESSAGE_ID_PREFIX,
                body=self.discord_message_builder.build_discord_message_body(content),
                due_at=now,
                cause="event",
            )

    async def mark_deleted_in_discord(
        self,
        account_id: int,
        *,
        discord_webhook_address: DiscordWebhookAddress,
        response_status: int | None,
        deleted_at: datetime,
    ) -> None:
        """Discord answered 404, Unknown Webhook or Invalid Webhook Token for that webhook (and thread): stop it and
        fail its pending messages. Nothing when the account no longer has that webhook and thread (it set another
        since, where its messages now go, or removed it) or it is marked already."""
        if not await self.repository.mark_discord_webhook_deleted_in_discord(
            account_id,
            discord_webhook_id=discord_webhook_address.discord_webhook_id,
            discord_thread_id=discord_webhook_address.discord_thread_id,
            deleted_at=deleted_at,
        ):
            return
        await self.repository.fail_pending_account_deliveries(
            account_id,
            receiver_kinds=[AccountWebhookReceiverKind.DISCORD],
            reason=AccountWebhookFailureReason.DISCORD_WEBHOOK_DELETED,
        )
        logger.warning(
            "Discord answered 404, Unknown Webhook or Invalid Webhook Token: the account's Discord webhook is gone",
            account_id=account_id,
            response_status=response_status,
        )
