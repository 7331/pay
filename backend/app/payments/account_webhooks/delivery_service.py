"""Sends queued webhook and Discord messages, each at least once. An event is claimed and
queued in one transaction, so none is lost or queued twice, and an outcome counts only while the delivery still holds
the lease its claim set. A crash between sending and saving sends the message again, so receivers drop repeats by
``webhook-id``."""

import asyncio
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import functools
from http import HTTPStatus
import random

import httpx2
from pydantic import BaseModel, ConfigDict, SecretStr
from redis.asyncio import Redis
from standardwebhooks.webhooks import Webhook
import structlog

from app.infrastructure.postgres.client import SessionFactory
from app.payments.account_events.service import AccountEventService
from app.payments.account_webhooks.configuration import AccountWebhookSettings
from app.payments.account_webhooks.discord_delivery import AccountDiscordMessageSender
from app.payments.account_webhooks.enums import (
    AccountWebhookDeliveryStatus,
    AccountWebhookFailureReason,
    AccountWebhookReceiverKind,
    WebhookMessageIDPrefix,
)
from app.payments.account_webhooks.models import (
    AttemptOutcome,
    CheckedReceiverAddress,
    DiscordMessageAnswer,
    DiscordWebhookAddress,
)
from app.payments.account_webhooks.repository import AccountWebhookRepository
from app.payments.account_webhooks.service import (
    AccountWebhookService,
    derive_discord_webhook_token_key,
    derive_webhook_secret_key,
    open_webhook_secret,
)
from app.payments.account_webhooks.store import DiscordSendPauseStore
from app.payments.account_webhooks.tables import AccountDiscordWebhook, AccountWebhookDelivery
from app.payments.account_webhooks.webhook_url_checker import WebhookURLChecker
from app.payments.invoices.wiring_models import InvoiceWiring

logger = structlog.get_logger(__name__)


class StandardWebhookDeliveryTarget(BaseModel):
    """A claimed webhook delivery's URL and secret, read in the claim's transaction."""

    model_config = ConfigDict(frozen=True)

    url: str
    secret: SecretStr


class AccountWebhookDeliveryService:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        webhook_http_client: httpx2.AsyncClient,
        discord_http_client: httpx2.AsyncClient,
        redis: Redis,
        wiring: InvoiceWiring,
        webhook_settings: AccountWebhookSettings,
        # How often each loop looks for due deliveries (run_api_loops).
        delivery_interval_seconds: float = 2.0,
        # One request to a webhook receiver or to Discord.
        attempt_timeout_seconds: float = 15.0,
        # Twice the longest a pass keeps a delivery out (60 s), so a lease never ends while its attempt is still out or
        # before its outcome is recorded.
        delivery_lease: timedelta = timedelta(minutes=2),
        retry_delays: tuple[timedelta, ...] = (
            timedelta(seconds=5),
            timedelta(minutes=5),
            timedelta(minutes=30),
            timedelta(hours=2),
            timedelta(hours=5),
            timedelta(hours=10),
            timedelta(hours=14),
            timedelta(hours=20),
            timedelta(hours=24),
        ),
    ) -> None:
        self.delivery_interval_seconds = delivery_interval_seconds
        self.attempt_timeout_seconds = attempt_timeout_seconds
        self.delivery_lease = delivery_lease
        self.retry_delays = retry_delays
        self.session_factory = session_factory
        self.wiring = wiring
        self.build_account_webhook_service = functools.partial(
            AccountWebhookService,
            public_base_url=wiring.public_base_url,
            chains_service=wiring.chains_service,
            invoice_settings=wiring.invoice_settings,
            allow_private_hosts=webhook_settings.webhook_allow_private_hosts,
        )
        self.discord_send_pause_store = DiscordSendPauseStore(client=redis)
        # No kept-alive connections for webhooks (lifespan/lifespan.py): a pooled connection is reused by IP
        # alone.
        self.webhook_http_client = webhook_http_client
        self.webhook_url_checker = WebhookURLChecker(allow_private_hosts=webhook_settings.webhook_allow_private_hosts)
        self.webhook_sealing_key = derive_webhook_secret_key(wiring.invoice_settings.invoice_salt_seed)
        self.discord_webhook_sealing_key = derive_discord_webhook_token_key(wiring.invoice_settings.invoice_salt_seed)
        self.account_discord_message_sender = AccountDiscordMessageSender(
            http_client=discord_http_client,
            e2e_discord_api_base_url=webhook_settings.e2e_discord_api_base_url,
            discord_send_pause_store=self.discord_send_pause_store,
            attempt_timeout_seconds=attempt_timeout_seconds,
        )

    async def deliver_account_webhooks(self) -> None:
        """Queues new events and sends due webhooks until none is left. Each attempt runs on its own, so a slow receiver
        does not keep the next deliveries waiting."""
        account_ids_by_attempt: dict[asyncio.Task[None], int] = {}
        more_events_waiting = True
        async with asyncio.TaskGroup() as attempt_task_group:
            while more_events_waiting or account_ids_by_attempt:
                more_events_waiting = await self.queue_account_event_deliveries()
                async with self.session_factory() as session, session.begin():
                    repository = AccountWebhookRepository(session=session)
                    deliveries = await repository.claim_due_webhook_deliveries(
                        limit=50 - len(account_ids_by_attempt),
                        # So an account whose receiver answers slowly holds up its own deliveries and nobody else's.
                        limit_per_account=5,
                        attempts_out_by_account_id=Counter(account_ids_by_attempt.values()),
                        lease=self.delivery_lease,
                    )
                    targets = await self.read_delivery_targets(repository, deliveries=deliveries)
                for delivery in deliveries:
                    attempt_task = attempt_task_group.create_task(
                        self.deliver_claimed_webhook(delivery, target=targets.get(delivery.id))
                    )
                    account_ids_by_attempt[attempt_task] = delivery.account_id
                if account_ids_by_attempt and not more_events_waiting:
                    await asyncio.wait(
                        account_ids_by_attempt,
                        timeout=self.delivery_interval_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                account_ids_by_attempt = {
                    attempt_task: account_id
                    for attempt_task, account_id in account_ids_by_attempt.items()
                    if not attempt_task.done()
                }

    async def queue_account_event_deliveries(self, *, events_per_claim: int = 200) -> bool:
        """Queues the webhook and Discord messages of new account events. True when it took a full batch, so more may be
        waiting."""
        async with self.session_factory() as session, session.begin():
            account_event_service = AccountEventService(
                session, public_base_url=self.wiring.public_base_url, chains_service=self.wiring.chains_service
            )
            claimed_event_count, account_events = await account_event_service.claim_account_events_for_webhooks(
                limit=events_per_claim
            )
            if account_events:
                account_webhook_service = self.build_account_webhook_service(session)
                # Endpoint rows are locked first, then Discord rows.
                await account_webhook_service.queue_webhook_deliveries(account_events)
                await account_webhook_service.queue_discord_messages(account_events)
        return claimed_event_count == events_per_claim

    async def deliver_account_discord_messages(self, *, messages_per_pass: int = 20) -> bool:
        """One Discord pass. False when it took a full batch, so the loop runs the next at once."""
        if await self.discord_send_pause_store.is_discord_sending_paused():
            return True
        async with self.session_factory() as session, session.begin():
            repository = AccountWebhookRepository(session=session)
            discord_deliveries, lease_ends_at_by_account_id = await repository.claim_due_discord_deliveries(
                limit=messages_per_pass,
                # So one account's backlog cannot take a whole Discord pass from the others.
                messages_per_account=5,
                lease=self.delivery_lease,
            )
            if not discord_deliveries:
                return True
            discord_deliveries_by_account_id: dict[int, list[AccountWebhookDelivery]] = defaultdict(list)
            for delivery in discord_deliveries:
                discord_deliveries_by_account_id[delivery.account_id].append(delivery)
            discord_targets = await self.read_discord_delivery_targets(
                repository, account_ids=sorted(discord_deliveries_by_account_id)
            )
        await self.deliver_claimed_discord_messages(
            discord_deliveries_by_account_id,
            targets=discord_targets,
            lease_ends_at_by_account_id=lease_ends_at_by_account_id,
        )
        return len(discord_deliveries) < messages_per_pass

    async def deliver_claimed_webhook(
        self, delivery: AccountWebhookDelivery, *, target: StandardWebhookDeliveryTarget | None
    ) -> None:
        outcome = await self.attempt_delivery(delivery, target=target)
        now = datetime.now(UTC)
        async with self.session_factory() as session, session.begin():
            status, _next_attempt_at = await self.record_attempt(
                delivery, repository=AccountWebhookRepository(session=session), outcome=outcome, now=now
            )
        self.log_delivery_attempted(delivery, outcome=outcome, status=status)
        # A 410 disables the webhook in a transaction after the outcome's: it locks the endpoint and then every pending
        # delivery of the account, which another attempt may be recording.
        # An invoice callback's 410 fails that delivery alone (``record_attempt``): its URL is not the webhook's.
        if (
            target is not None
            and outcome.failure_reason is AccountWebhookFailureReason.RECEIVER_GONE
            and delivery.receiver_kind == AccountWebhookReceiverKind.STANDARD_WEBHOOK.value
        ):
            async with self.session_factory() as session, session.begin():
                await self.build_account_webhook_service(session).disable_after_receiver_gone(
                    delivery.account_id, url=target.url, disabled_at=now
                )

    async def deliver_claimed_discord_messages(
        self,
        deliveries_by_account_id: dict[int, list[AccountWebhookDelivery]],
        *,
        targets: dict[int, DiscordWebhookAddress],
        lease_ends_at_by_account_id: dict[int, datetime],
    ) -> None:
        account_ids = sorted(deliveries_by_account_id)
        async with asyncio.TaskGroup() as send_task_group:
            send_tasks = [
                send_task_group.create_task(
                    self.send_discord_messages_of_account(
                        deliveries_by_account_id[account_id], target=targets.get(account_id)
                    )
                )
                for account_id in account_ids
            ]
        answers_by_account = [send_task.result() for send_task in send_tasks]
        now = datetime.now(UTC)
        async with self.session_factory() as session, session.begin():
            account_webhook_service = self.build_account_webhook_service(session)
            # Webhook rows first, in account_id order, then the messages (the order every writer takes).
            current_discord_webhooks_by_account_id = {
                discord_webhook.account_id: discord_webhook
                for discord_webhook in await account_webhook_service.repository.lock_discord_webhooks_for_recording(
                    account_ids
                )
            }
            for account_id, answers in zip(account_ids, answers_by_account, strict=True):
                await self.record_account_discord_send_result(
                    deliveries_by_account_id[account_id],
                    answers=answers,
                    target=targets.get(account_id),
                    current_discord_webhook=current_discord_webhooks_by_account_id.get(account_id),
                    account_lease_ends_at=lease_ends_at_by_account_id[account_id],
                    account_webhook_service=account_webhook_service,
                    now=now,
                )

    async def send_discord_messages_of_account(
        self, deliveries: list[AccountWebhookDelivery], *, target: DiscordWebhookAddress | None
    ) -> list[DiscordMessageAnswer]:
        if target is None:
            no_target_outcome = AttemptOutcome(failure_reason=AccountWebhookFailureReason.NO_WEBHOOK)
            return [DiscordMessageAnswer(outcome=no_target_outcome) for _delivery in deliveries]
        return await self.account_discord_message_sender.send_account_discord_messages(deliveries, target=target)

    async def read_delivery_targets(
        self, repository: AccountWebhookRepository, *, deliveries: list[AccountWebhookDelivery]
    ) -> dict[int, StandardWebhookDeliveryTarget]:
        """Each delivery's URL and its account's opened secret, by delivery id: a rotated secret or a changed URL
        applies to the next attempt. A webhook delivery goes to the account's current URL, an invoice callback to its
        own. An account whose secret does not open or that has no webhook gets no target, nor does a webhook delivery
        of an account whose webhook a 410 disabled: those deliveries fail as unsendable."""
        if not deliveries:
            return {}
        secrets_by_account_id: dict[int, SecretStr] = {}
        webhook_urls_by_account_id: dict[int, str] = {}
        for endpoint in await repository.list_endpoints_of_accounts(
            sorted({delivery.account_id for delivery in deliveries})
        ):
            secret = open_webhook_secret(
                endpoint.encrypted_secret, account_id=endpoint.account_id, encryption_key=self.webhook_sealing_key
            )
            if secret is None:
                self.log_secret_does_not_open(endpoint.account_id)
                continue
            secrets_by_account_id[endpoint.account_id] = secret
            if endpoint.disabled_at is None:
                webhook_urls_by_account_id[endpoint.account_id] = endpoint.url
        targets: dict[int, StandardWebhookDeliveryTarget] = {}
        for delivery in deliveries:
            secret = secrets_by_account_id.get(delivery.account_id)
            url = (
                delivery.receiver_url
                if delivery.receiver_kind == AccountWebhookReceiverKind.INVOICE_CALLBACK.value
                else webhook_urls_by_account_id.get(delivery.account_id)
            )
            if secret is not None and url:
                targets[delivery.id] = StandardWebhookDeliveryTarget(url=url, secret=secret)
        return targets

    def log_secret_does_not_open(self, account_id: int) -> None:
        logger.warning(
            "An account's webhook secret or Discord webhook token does not open under this seed; its deliveries fail",
            account_id=account_id,
        )

    async def read_discord_delivery_targets(
        self, repository: AccountWebhookRepository, *, account_ids: list[int]
    ) -> dict[int, DiscordWebhookAddress]:
        """Each account's current Discord webhook, its token opened; none for one deleted in Discord or whose token
        does not open, so its messages fail as unsendable."""
        targets: dict[int, DiscordWebhookAddress] = {}
        for discord_webhook in await repository.list_discord_webhooks_of_accounts(account_ids):
            if discord_webhook.deleted_in_discord_at is not None:
                continue
            discord_webhook_token = open_webhook_secret(
                discord_webhook.encrypted_discord_webhook_token,
                account_id=discord_webhook.account_id,
                encryption_key=self.discord_webhook_sealing_key,
            )
            if discord_webhook_token is None:
                self.log_secret_does_not_open(discord_webhook.account_id)
                continue
            targets[discord_webhook.account_id] = DiscordWebhookAddress(
                discord_webhook_id=discord_webhook.discord_webhook_id,
                discord_webhook_token=discord_webhook_token,
                discord_thread_id=discord_webhook.discord_thread_id,
            )
        return targets

    async def attempt_delivery(
        self, delivery: AccountWebhookDelivery, *, target: StandardWebhookDeliveryTarget | None
    ) -> AttemptOutcome:
        if target is None:
            return AttemptOutcome(failure_reason=AccountWebhookFailureReason.NO_WEBHOOK)
        try:
            # A whole webhook attempt (DNS 5 s, then 15 s per httpx2 phase, which a receiver trickling bytes could renew)
            # stops here, as an account's Discord sends stop at 60 s (discord_delivery.py).
            async with asyncio.timeout(60.0):
                return await self.post_webhook_delivery(delivery, target=target)
        except TimeoutError:
            return AttemptOutcome(failure_reason=AccountWebhookFailureReason.TIMEOUT)
        # Broad on purpose: the URL and the answer are the receiver's, and one that crashes its attempt must fail that
        # delivery alone, not cancel the pass and hold up every other account's deliveries.
        except Exception:
            logger.exception(
                "A webhook attempt raised unexpectedly; that delivery is recorded as failed and retried",
                account_id=delivery.account_id,
                delivery_id=delivery.id,
            )
            return AttemptOutcome(failure_reason=AccountWebhookFailureReason.CONNECTION_FAILED)

    def read_sent_webhook_id(self, delivery: AccountWebhookDelivery) -> str:
        """The ``webhook-id`` header: the stored message id, except an invoice callback's, which is sent with the account
        event's public id like the account webhook's delivery of the same event (the stored one only keeps the rows
        unique). A delivery queued before migration 0036 keeps the integer event id it was first sent with."""
        if delivery.receiver_kind == AccountWebhookReceiverKind.INVOICE_CALLBACK.value:
            return delivery.webhook_message_id.removeprefix(WebhookMessageIDPrefix.INVOICE_CALLBACK)
        return delivery.webhook_message_id

    async def post_webhook_delivery(
        self, delivery: AccountWebhookDelivery, *, target: StandardWebhookDeliveryTarget
    ) -> AttemptOutcome:
        match await self.webhook_url_checker.resolve_receiver_address(target.url):
            case AccountWebhookFailureReason() as failure_reason:
                return AttemptOutcome(failure_reason=failure_reason)
            case CheckedReceiverAddress() as checked_address:
                pass
        attempted_at = datetime.now(UTC)
        sent_webhook_id = self.read_sent_webhook_id(delivery)
        signature = Webhook(target.secret.get_secret_value()).sign(
            msg_id=sent_webhook_id, timestamp=attempted_at, data=delivery.body
        )
        headers = {
            "Host": checked_address.host_header,
            "Content-Type": "application/json",
            "User-Agent": "pay-7331-webhooks/1",
            "webhook-id": sent_webhook_id,
            "webhook-timestamp": str(int(attempted_at.timestamp())),
            "webhook-signature": signature,
        }
        receiver_host = checked_address.hostname
        try:
            async with self.webhook_http_client.stream(
                "POST",
                checked_address.request_url,
                content=delivery.body.encode(),
                headers=headers,
                extensions={"sni_hostname": checked_address.hostname},
                timeout=self.attempt_timeout_seconds,
            ) as response:
                response_status = response.status_code
                retry_after_text = response.headers.get("Retry-After")
        except httpx2.TimeoutException:
            return AttemptOutcome(failure_reason=AccountWebhookFailureReason.TIMEOUT, receiver_host=receiver_host)
        except httpx2.HTTPError:
            return AttemptOutcome(
                failure_reason=AccountWebhookFailureReason.CONNECTION_FAILED, receiver_host=receiver_host
            )
        if 200 <= response_status < 300:
            return AttemptOutcome(failure_reason=None, response_status=response_status, receiver_host=receiver_host)
        return AttemptOutcome(
            response_status=response_status,
            failure_reason=(
                AccountWebhookFailureReason.RECEIVER_GONE
                if response_status == HTTPStatus.GONE
                else AccountWebhookFailureReason.HTTP_STATUS
            ),
            receiver_host=receiver_host,
            retry_not_before=self.read_retry_after_until(retry_after_text, answered_at=datetime.now(UTC)),
        )

    def log_delivery_attempted(
        self, delivery: AccountWebhookDelivery, *, outcome: AttemptOutcome, status: AccountWebhookDeliveryStatus
    ) -> None:
        logger.info(
            "A webhook delivery attempt finished",
            account_id=delivery.account_id,
            delivery_id=delivery.id,
            receiver_kind=delivery.receiver_kind,
            event_type=delivery.event_type,
            attempt_count=delivery.attempt_count,
            receiver_host=outcome.receiver_host,
            delivered=outcome.failure_reason is None,
            response_status=outcome.response_status,
            failure_reason=outcome.failure_reason.value if outcome.failure_reason else None,
            status=status.value,
        )

    async def record_account_discord_send_result(
        self,
        deliveries: list[AccountWebhookDelivery],
        *,
        answers: list[DiscordMessageAnswer],
        target: DiscordWebhookAddress | None,
        current_discord_webhook: AccountDiscordWebhook | None,
        account_lease_ends_at: datetime,
        account_webhook_service: AccountWebhookService,
        now: datetime,
    ) -> None:
        """Writes one account's sent messages, releases the ones held back unsent and ends the account's lease: its next
        messages may go once the rate limit allows and the failed one (if any) is due again, so none overtakes it. When the
        account set another webhook (or thread) while the messages were out, the old one's hold does not apply: they are
        all due now, to the new one."""
        repository = account_webhook_service.repository
        account_id = deliveries[0].account_id
        discord_webhook_replaced = (
            target is not None
            and current_discord_webhook is not None
            and (current_discord_webhook.discord_webhook_id, current_discord_webhook.discord_thread_id)
            != (target.discord_webhook_id, target.discord_thread_id)
        )
        # A hold ends the sends, so only the last answer can have one.
        account_next_send_at = now
        if answers and answers[-1].rate_limit_hold_until is not None:
            account_next_send_at = answers[-1].rate_limit_hold_until
        for delivery, answer in zip(deliveries, answers, strict=False):
            outcome = answer.outcome
            lease_ends_at = self.read_lease_end(delivery)
            discord_webhook_deleted = outcome.failure_reason is AccountWebhookFailureReason.DISCORD_WEBHOOK_DELETED
            if discord_webhook_deleted and discord_webhook_replaced:
                await repository.release_attempted_delivery(
                    delivery.id,
                    lease_ends_at=lease_ends_at,
                    next_attempt_at=now,
                    response_status=outcome.response_status,
                )
                self.log_delivery_attempted(delivery, outcome=outcome, status=AccountWebhookDeliveryStatus.PENDING)
                continue
            status, next_attempt_at = await self.record_attempt(
                delivery, repository=repository, outcome=outcome, now=now
            )
            if discord_webhook_deleted and target is not None:
                await account_webhook_service.mark_deleted_in_discord(
                    account_id,
                    discord_webhook_address=target,
                    response_status=outcome.response_status,
                    deleted_at=now,
                )
            if next_attempt_at is not None:
                account_next_send_at = max(account_next_send_at, next_attempt_at)
            self.log_delivery_attempted(delivery, outcome=outcome, status=status)
        for delivery in deliveries[len(answers) :]:
            await repository.release_unattempted_delivery(
                delivery.id, lease_ends_at=self.read_lease_end(delivery), next_attempt_at=account_next_send_at
            )
        await repository.end_account_discord_send_lease(
            account_id,
            lease_ends_at=account_lease_ends_at,
            next_discord_send_at=now if discord_webhook_replaced else account_next_send_at,
        )
        if discord_webhook_replaced:
            await repository.make_held_discord_deliveries_due_now(account_id)

    def read_lease_end(self, delivery: AccountWebhookDelivery) -> datetime:
        """The lease end the claim set on a delivery: its outcome is recorded only while the row still carries it."""
        if delivery.next_attempt_at is None:
            raise RuntimeError("a claimed delivery has no lease end")
        return delivery.next_attempt_at

    async def record_attempt(
        self,
        delivery: AccountWebhookDelivery,
        *,
        repository: AccountWebhookRepository,
        outcome: AttemptOutcome,
        now: datetime,
    ) -> tuple[AccountWebhookDeliveryStatus, datetime | None]:
        """Writes one sent delivery's outcome and answers its status now and, while pending, when it is due again (as
        sent: nothing is written once the delivery no longer carries this pass's lease)."""
        lease_ends_at = self.read_lease_end(delivery)
        if (failure_reason := outcome.failure_reason) is None:
            await repository.record_delivery_success(
                delivery.id, lease_ends_at=lease_ends_at, response_status=outcome.response_status, delivered_at=now
            )
            return AccountWebhookDeliveryStatus.DELIVERED, None
        # The schedule's span is about 3 days: a Discord message still answered 429 that long after it was queued fails.
        if outcome.retry_at is not None and now - delivery.queued_at < sum(self.retry_delays, timedelta()):
            await repository.record_delivery_rate_limited(
                delivery.id,
                lease_ends_at=lease_ends_at,
                response_status=outcome.response_status,
                next_attempt_at=outcome.retry_at,
            )
            return AccountWebhookDeliveryStatus.PENDING, outcome.retry_at
        # These end a delivery at once rather than on the schedule.
        is_final = failure_reason in {
            AccountWebhookFailureReason.NO_WEBHOOK,
            AccountWebhookFailureReason.DISCORD_WEBHOOK_DELETED,
            AccountWebhookFailureReason.DISCORD_MESSAGE_INVALID,
            AccountWebhookFailureReason.DISCORD_THREAD_REQUIRED,
            AccountWebhookFailureReason.RECEIVER_GONE,
        }
        next_attempt_at = (
            None
            if is_final or outcome.retry_at is not None
            else self.schedule_next_attempt(delivery.scheduled_failure_count + 1, failed_at=now)
        )
        if next_attempt_at is not None and outcome.retry_not_before is not None:
            next_attempt_at = max(next_attempt_at, outcome.retry_not_before)
        status = await repository.record_delivery_failure(
            delivery.id,
            lease_ends_at=lease_ends_at,
            response_status=outcome.response_status,
            failure_reason=failure_reason,
            next_attempt_at=next_attempt_at,
        )
        return status, next_attempt_at

    def schedule_next_attempt(self, scheduled_failure_count: int, *, failed_at: datetime) -> datetime | None:
        """When to try again after the ``scheduled_failure_count``-th failure (1-based); None once the schedule is out."""
        if scheduled_failure_count > len(self.retry_delays):
            return None
        delay = self.retry_delays[scheduled_failure_count - 1]
        jitter = delay * random.uniform(0, 0.1)  # noqa: S311  # spreads retries, not a secret
        return failed_at + delay + jitter

    def read_retry_after_until(
        self,
        retry_after_text: str | None,
        *,
        answered_at: datetime,
        # The longest it holds one delivery: a far date is honoured for an hour, then asked again.
        maximum_retry_after: timedelta = timedelta(hours=1),
    ) -> datetime | None:
        """When a ``Retry-After`` (delay-seconds or an HTTP-date) lets the next attempt go, at most
        ``maximum_retry_after`` after ``answered_at``; None when absent, unreadable or already past."""
        if not retry_after_text:
            return None
        retry_after_text = retry_after_text.strip()
        # Longer numbers are not parsed (int() raises on thousands of digits): they are past the maximum anyway.
        if retry_after_text.isdecimal() and len(retry_after_text) > 18:
            wait = maximum_retry_after
        elif retry_after_text.isdecimal():
            wait = timedelta(seconds=min(int(retry_after_text), maximum_retry_after.total_seconds()))
        else:
            try:
                retry_after_moment = parsedate_to_datetime(retry_after_text)
            except TypeError, ValueError, OverflowError:
                return None
            if retry_after_moment.tzinfo is None:
                retry_after_moment = retry_after_moment.replace(tzinfo=UTC)
            wait = retry_after_moment - answered_at
        if wait <= timedelta():
            return None
        return answered_at + min(wait, maximum_retry_after)
