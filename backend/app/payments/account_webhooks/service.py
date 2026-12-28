"""An account's webhook for its own server, signed per Standard Webhooks (PLAN.md section 8.3,
https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md). Changing the URL or the
secret needs a fresh passkey check, so a stolen session cannot read payment news. When the receiver answers 410 Gone we
turn the webhook off until its URL is set again."""

from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.account_events.models import ClaimedAccountEvent
from app.payments.account_events.webhook_event_scope import WebhookEventScope
from app.payments.account_webhooks.delivery_presenter import AccountWebhookDeliveryPresenter
from app.payments.account_webhooks.enums import (
    AccountWebhookErrorCode,
    AccountWebhookFailureReason,
    AccountWebhookReceiverKind,
)
from app.payments.account_webhooks.models import (
    AccountWebhookDeliveryResponse,
    AccountWebhookResponse,
    ChangedAccountWebhookResponse,
)
from app.payments.account_webhooks.receiver_address_resolver import ReceiverAddressResolver
from app.payments.account_webhooks.repository import AccountWebhookRepository
from app.payments.account_webhooks.sample_webhook_events import SampleWebhookEventBuilder
from app.payments.account_webhooks.secret_encryption import AccountWebhookSecretCipher
from app.payments.account_webhooks.webhook_body_writer import WebhookBodyWriter
from app.payments.accounts.enums import ChallengePurpose
from app.payments.accounts.models import AccountAccess
from app.payments.accounts.service import AccountService
from app.payments.chains.service import ChainsService
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import PublicIDGenerator

logger = structlog.get_logger(__name__)

# An invoice callback's stored message id: the prefix and the account event's public id (unique beside the webhook's
# own row).
INVOICE_CALLBACK_MESSAGE_ID_PREFIX = "callback_"
# A test message's webhook-id starts with it (the docs promise that marker); the rest is random, as a public id.
TEST_MESSAGE_ID_PREFIX = "test_"
LISTED_DELIVERY_COUNT = 20


class AccountWebhookService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        public_base_url: str,
        chains_service: ChainsService,
        invoice_salt_seed: SecretStr,
        allow_private_hosts: bool,
    ) -> None:
        self.repository = AccountWebhookRepository(session=session)
        self.account_service = AccountService(session, public_base_url=public_base_url, chains_service=chains_service)
        self.webhook_secret_cipher = AccountWebhookSecretCipher()
        self.encryption_key = self.webhook_secret_cipher.derive_webhook_secret_encryption_key(invoice_salt_seed)
        self.receiver_address_resolver = ReceiverAddressResolver(allow_private_hosts=allow_private_hosts)
        self.delivery_presenter = AccountWebhookDeliveryPresenter()
        self.webhook_body_writer = WebhookBodyWriter()

    async def read_account_webhook(self, account_id: int) -> AccountWebhookResponse:
        endpoint = await self.repository.find_endpoint(account_id)
        return AccountWebhookResponse(
            url=endpoint.url if endpoint is not None else None,
            disabled_at=endpoint.disabled_at if endpoint is not None else None,
            latest_deliveries=[
                self.delivery_presenter.present_delivery(delivery)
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
        account_webhook = await self.read_account_webhook(account_id)
        return ChangedAccountWebhookResponse(
            url=account_webhook.url,
            disabled_at=account_webhook.disabled_at,
            latest_deliveries=account_webhook.latest_deliveries,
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
        self.receiver_address_resolver.split_webhook_url(url)
        await self.verify_change(account_access, credential_json=credential_json)
        account_id = account_access.account_id
        endpoint = await self.repository.find_endpoint(account_id)
        new_secret = None
        if endpoint is None:
            new_secret = self.webhook_secret_cipher.generate_webhook_secret()
            await self.repository.insert_endpoint(
                account_id,
                url=url,
                encrypted_secret=self.webhook_secret_cipher.seal_webhook_secret(
                    new_secret, account_id=account_id, encryption_key=self.encryption_key
                ),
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
        await self.verify_change(account_access, credential_json=credential_json)
        account_id = account_access.account_id
        if await self.repository.find_endpoint(account_id) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_NOT_SET)
        new_secret = self.webhook_secret_cipher.generate_webhook_secret()
        await self.repository.update_endpoint(
            account_id,
            encrypted_secret=self.webhook_secret_cipher.seal_webhook_secret(
                new_secret, account_id=account_id, encryption_key=self.encryption_key
            ),
        )
        logger.info("Account webhook secret rotated after a fresh passkey check", account_id=account_id)
        return await self.read_changed_account_webhook(account_id, new_secret=new_secret.get_secret_value())

    async def remove_account_webhook(self, account_access: AccountAccess) -> None:
        """The URL and its secret go; so do the pending deliveries signed with it, invoice callbacks included."""
        account_id = account_access.account_id
        if await self.repository.delete_endpoint(account_id):
            await self.repository.fail_pending_account_deliveries(
                account_id,
                receiver_kinds=[
                    AccountWebhookReceiverKind.STANDARD_WEBHOOK,
                    AccountWebhookReceiverKind.INVOICE_CALLBACK,
                ],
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

    async def check_invoice_callback_url(self, account_id: int, *, callback_url: str) -> None:
        """An invoice's ``callback_url``: the webhook URL's rules (https, no user info or fragment, no address off the
        public internet), and an account webhook whose secret signs it. The invoices domain's
        ``InvoiceCallbackURLChecker``, wired by app/lifespan (this domain sits above invoices)."""
        self.receiver_address_resolver.split_webhook_url(callback_url)
        if await self.repository.find_endpoint(account_id) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CALLBACK_URL_NEEDS_WEBHOOK)

    async def raise_unless_webhook_is_sendable(self, account_id: int) -> None:
        """A test event or resend needs a webhook that a 410 has not disabled."""
        endpoint = await self.repository.find_endpoint(account_id)
        if endpoint is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_NOT_SET)
        if endpoint.disabled_at is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.WEBHOOK_DISABLED)

    async def queue_test_delivery(
        self,
        account_access: AccountAccess,
        *,
        event_type: str,
        chains_service: ChainsService,
        public_base_url: str,
    ) -> AccountWebhookDeliveryResponse:
        """``webhook.test`` with a message, or a sample invoice or customer address in the state ``event_type``
        leaves one in, signed like a real event and marked as a test (sample_webhook_events.py)."""
        account_id = account_access.account_id
        await self.raise_unless_webhook_is_sendable(account_id)
        now = datetime.now(UTC)
        data = SampleWebhookEventBuilder(
            chains_service=chains_service,
            public_base_url=public_base_url,
            destination_address=account_access.payout_address,
        ).build_sample_event_data(event_type, now=now)
        delivery = await self.repository.insert_delivery(
            account_id,
            receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK,
            account_event_id=None,
            webhook_message_id=PublicIDGenerator().generate_public_id(TEST_MESSAGE_ID_PREFIX),
            event_type=event_type,
            body=self.webhook_body_writer.build_webhook_body(event_type, occurred_at=now, data=data, is_test=True),
            due_at=now,
        )
        if delivery is None:
            raise RuntimeError("a fresh test message id collided")
        logger.info(
            "A webhook delivery was queued",
            account_id=account_id,
            delivery_id=delivery.id,
            event_type=delivery.event_type,
            cause="test",
        )
        return self.delivery_presenter.present_delivery(delivery)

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
        logger.info(
            "A webhook delivery was queued",
            account_id=account_access.account_id,
            delivery_id=delivery.id,
            event_type=delivery.event_type,
            cause="resend",
        )
        return self.delivery_presenter.present_delivery(delivery)

    async def queue_claimed_account_events(self, account_events: list[ClaimedAccountEvent]) -> None:
        """Queues each event the webhook sends (``WebhookEventScope``, the same rule an API token reads events by) whose
        account set its webhook before it and no 410 disabled it (the endpoint rows locked for share, so a disabling
        waits and then fails these too); ``account.*`` and ``operator.alert`` are not part of the webhook's contract
        (PLAN.md section 8.3). An invoice event also goes to its invoice's ``callback_url``, if it has one."""
        invoice_events = [
            account_event
            for account_event in account_events
            if WebhookEventScope().is_webhook_event(
                invoice_id=account_event.account_event_response.invoice_id,
                event_type=account_event.account_event_response.type,
            )
        ]
        endpoints_by_account_id = {
            endpoint.account_id: endpoint
            for endpoint in await self.repository.list_endpoints_of_accounts(
                sorted({invoice_event.account_id for invoice_event in invoice_events}), lock_for_share=True
            )
        }
        now = datetime.now(UTC)
        for invoice_event in invoice_events:
            endpoint = endpoints_by_account_id.get(invoice_event.account_id)
            if endpoint is None:
                continue
            await self.queue_invoice_callback(invoice_event, now=now)
            if (
                endpoint.disabled_at is not None
                or invoice_event.account_event_response.created_at < endpoint.created_at
            ):
                continue
            delivery = await self.repository.insert_delivery(
                invoice_event.account_id,
                receiver_kind=AccountWebhookReceiverKind.STANDARD_WEBHOOK,
                account_event_id=invoice_event.account_event_id,
                webhook_message_id=invoice_event.account_event_response.id,
                event_type=invoice_event.account_event_response.type,
                body=self.webhook_body_writer.build_webhook_body(
                    invoice_event.account_event_response.type,
                    occurred_at=invoice_event.account_event_response.created_at,
                    data=invoice_event.account_event_response.data,
                ),
                due_at=now,
            )
            if delivery is not None:
                logger.info(
                    "A webhook delivery was queued",
                    account_id=invoice_event.account_id,
                    delivery_id=delivery.id,
                    event_type=delivery.event_type,
                    cause="event",
                )

    async def queue_invoice_callback(self, invoice_event: ClaimedAccountEvent, *, now: datetime) -> None:
        """Queues the event to its invoice's ``callback_url`` when the invoice has one (read from the event's invoice
        view, so the URL is the one the invoice was made with)."""
        if invoice_event.account_event_response.invoice_id is None:
            return
        match invoice_event.account_event_response.data:
            case {"invoice": {"callback_url": str() as callback_url}} if callback_url:
                pass
            case _:
                return
        delivery = await self.repository.insert_delivery(
            invoice_event.account_id,
            receiver_kind=AccountWebhookReceiverKind.INVOICE_CALLBACK,
            account_event_id=invoice_event.account_event_id,
            webhook_message_id=f"{INVOICE_CALLBACK_MESSAGE_ID_PREFIX}{invoice_event.account_event_response.id}",
            event_type=invoice_event.account_event_response.type,
            body=self.webhook_body_writer.build_webhook_body(
                invoice_event.account_event_response.type,
                occurred_at=invoice_event.account_event_response.created_at,
                data=invoice_event.account_event_response.data,
            ),
            due_at=now,
            receiver_url=callback_url,
        )
        if delivery is not None:
            logger.info(
                "A webhook delivery was queued",
                account_id=invoice_event.account_id,
                delivery_id=delivery.id,
                event_type=delivery.event_type,
                cause="invoice_callback",
            )
