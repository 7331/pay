"""Read types of the account webhook domain's delivery loop.

Wire bodies of the account webhook and Discord webhook routes.

Typed log records of account webhooks and Discord webhooks. Ids, types, codes and the receiver's host only: never
the URL's path or query, a body, a secret or a Discord webhook's token.
"""

from datetime import datetime
import logging

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

from app.payments.account_webhooks.enums import (
    AccountDiscordWebhookStatus,
    AccountWebhookDeliveryStatus,
    AccountWebhookFailureReason,
    WebhookTestEventType,
)
from app.payments.account_webhooks.tables import OPERATOR_ALERT_REPEAT_HOURS_MAXIMUM, WEBHOOK_URL_MAXIMUM_LENGTH
from app.shared.logging import LogEvent
from app.shared.models import ApiRequest, ApiResponse


class LocalForkWebhookSwitches(BaseModel):
    """The fork e2e's test-only settings; off on every other deployment (configuration.py)."""

    model_config = ConfigDict(frozen=True)

    allow_private_hosts: bool
    # Where Discord messages go instead of Discord; empty: to Discord.
    e2e_discord_api_base_url: str


class AttemptOutcome(BaseModel):
    """What one claimed delivery came to in a pass."""

    model_config = ConfigDict(frozen=True)

    delivered: bool
    response_status: int | None
    failure_reason: AccountWebhookFailureReason | None
    receiver_host: str
    # Set for a Discord 429 (its `retry_after`): when it is due again, outside the schedule.
    retry_at: datetime | None = None
    # A webhook receiver's `Retry-After` on a failure, capped: the scheduled retry goes no earlier than this.
    retry_not_before: datetime | None = None


class DiscordMessageAnswer(BaseModel):
    """What one Discord message came to, read from Discord's answer without waiting on anything: what the pass must
    still tell Redis (the invalid request count, a pause of every send) is done after the sends' timeout, so the
    timeout cannot cancel it and lose the outcome."""

    model_config = ConfigDict(frozen=True)

    outcome: AttemptOutcome
    # When the account's next message may go (a spent bucket's reset or a 429's `retry_after`); None: at once.
    rate_limit_hold_until: datetime | None
    # A 401, 403 or 429 not scoped `shared`: counts toward Discord's invalid request limit (store.py).
    counts_as_invalid_request: bool = False
    # A global or unexplained 429: every account's sends pause this long, for this reason (store.py).
    sending_pause_seconds: float | None = None
    sending_pause_reason: str | None = None


class AccountDiscordSendResult(BaseModel):
    """What one account's claimed Discord messages came to in a pass: an outcome for each one sent, in order; the
    ones after them were held back unsent."""

    model_config = ConfigDict(frozen=True)

    attempted_outcomes: list[AttemptOutcome]
    # Discord's rate limit for the webhook: a spent bucket's reset or a 429's `retry_after`. None: none known.
    rate_limit_hold_until: datetime | None


class StandardWebhookDeliveryTarget(BaseModel):
    """A claimed webhook delivery's URL and secret, read in the claim's transaction."""

    model_config = ConfigDict(frozen=True)

    url: str
    secret: str


class DiscordDeliveryTarget(BaseModel):
    """A claimed Discord message's webhook, its token opened, read in the claim's transaction."""

    model_config = ConfigDict(frozen=True)

    discord_webhook_id: str
    discord_webhook_token: SecretStr
    discord_thread_id: str | None


class CheckedReceiverAddress(BaseModel):
    """A webhook URL resolved and checked: connect to ``request_url`` (the checked IP), send ``host_header``, verify
    TLS against ``hostname``."""

    model_config = ConfigDict(frozen=True)

    request_url: str
    host_header: str
    hostname: str
    scheme: str


class DiscordWebhookAddress(BaseModel):
    model_config = ConfigDict(frozen=True)

    discord_webhook_id: str
    discord_webhook_token: SecretStr
    discord_thread_id: str | None


class DiscordErrorBody(BaseModel):
    """The parts read from the JSON object Discord answers a refused message with, each as it came: a part missing or of
    another type is the reader's to judge (discord_answer_reader.py)."""

    model_config = ConfigDict(frozen=True)

    code: object = None
    retry_after: object = None
    is_global: object = Field(default=None, alias="global")


class SetAccountWebhookRequest(ApiRequest):
    """PUT /account/webhook: the URL and `credential.toJSON()` of the passkey check from
    `POST /account/webhook/change-options`."""

    url: str = Field(min_length=1, max_length=WEBHOOK_URL_MAXIMUM_LENGTH)
    credential: dict[str, JsonValue]


class RotateAccountWebhookSecretRequest(ApiRequest):
    """POST /account/webhook/secret-rotation: `credential.toJSON()` of the passkey check."""

    credential: dict[str, JsonValue]


class SendTestWebhookEventRequest(ApiRequest):
    """POST /account/webhook/test-events: ``webhook.test`` (a message) or one of the invoice or deposit address
    event types, sent with a sample. Left out (no body), ``webhook.test``."""

    event_type: WebhookTestEventType = WebhookTestEventType.WEBHOOK_TEST


class AccountWebhookDeliveryResponse(ApiResponse):
    # `whd_...`: names the delivery in its resend path.
    id: str
    # The `webhook-id` header it is sent with: the event's id (`evt_...`), or `test_...` for a test.
    webhook_id: str
    event_type: str
    status: AccountWebhookDeliveryStatus
    attempt_count: int
    # Pending only: when the next attempt goes.
    next_attempt_at: datetime | None
    last_response_status: int | None
    # Why the last attempt failed; the discord_* reasons and rate_limited are a Discord message's. Null after a 2xx.
    last_failure_reason: AccountWebhookFailureReason | None
    created_at: datetime


class AccountWebhookResponse(ApiResponse):
    # null: no webhook set.
    url: str | None
    # When the receiver answered 410 Gone and sending stopped; null while it is on. Setting the URL again clears it.
    disabled_at: datetime | None
    # The newest 20 deliveries, newest first.
    latest_deliveries: list[AccountWebhookDeliveryResponse]


class ChangedAccountWebhookResponse(AccountWebhookResponse):
    """The answer to setting the URL or rotating the secret."""

    # `whsec_...`, set only when this change made a new secret (the first URL set, every rotation); never shown again.
    secret: str | None


class SetAccountDiscordWebhookRequest(ApiRequest):
    """PUT /account/discord-webhook: the channel webhook's URL (Discord's "Copy Webhook URL") and `credential.toJSON()`
    of the passkey check from `POST /account/discord-webhook/change-options`."""

    url: str = Field(min_length=1, max_length=WEBHOOK_URL_MAXIMUM_LENGTH)
    credential: dict[str, JsonValue]


class AccountDiscordWebhookResponse(ApiResponse):
    """The account's Discord webhook as /settings shows it: never the URL or its token."""

    # The webhook's id (the number in its URL); null: none set.
    discord_webhook_id: str | None
    # The thread messages go to (`?thread_id=` of the pasted URL, for a forum or media channel); null: the channel.
    discord_thread_id: str | None = None
    # deleted_in_discord: Discord answered 404, Unknown Webhook or Invalid Webhook Token and sending stopped. Null: none
    # set.
    status: AccountDiscordWebhookStatus | None
    deleted_in_discord_at: datetime | None
    # The newest message queued to it (a test or an invoice event), to show whether it went out.
    latest_message: AccountWebhookDeliveryResponse | None
    # On the operator's account with a webhook set: how often an operator alert that lasts is raised again, in hours,
    # 0 for never. Null on every other account (it gets no operator alerts) or without a webhook.
    operator_alert_repeat_hours: int | None = None


class SetOperatorAlertRepeatRequest(ApiRequest):
    """PUT /account/discord-webhook/operator-alert-repeat: hours between reminders of a lasting operator alert, 0 for
    none (alert once per problem)."""

    operator_alert_repeat_hours: int = Field(ge=0, le=OPERATOR_ALERT_REPEAT_HOURS_MAXIMUM)


class AccountWebhookSet(LogEvent):
    message = "Account webhook URL set after a fresh passkey check"
    operation = "account_webhook"
    account_id: int
    # True when this made the webhook's first secret.
    new_secret: bool


class AccountWebhookSecretRotated(LogEvent):
    message = "Account webhook secret rotated after a fresh passkey check"
    operation = "account_webhook"
    account_id: int


class AccountWebhookRemoved(LogEvent):
    message = "Account webhook removed; its pending deliveries failed"
    operation = "account_webhook"
    account_id: int


class AccountWebhookDisabledByReceiver(LogEvent):
    level = logging.WARNING
    message = "The webhook receiver answered 410 Gone: the account's webhook is disabled; its pending deliveries failed"
    operation = "account_webhook"
    account_id: int


class AccountWebhookDeliveryQueued(LogEvent):
    message = "A webhook delivery was queued"
    operation = "account_webhook_delivery"
    account_id: int
    delivery_id: int
    event_type: str
    # `event`, `test` or `resend`.
    cause: str


class AccountWebhookAttemptCrashed(LogEvent):
    level = logging.ERROR
    message = "A webhook attempt raised unexpectedly; that delivery is recorded as failed and retried"
    operation = "account_webhook_delivery"
    account_id: int
    delivery_id: int


class AccountWebhookDeliveryAttempted(LogEvent):
    message = "A webhook delivery attempt finished"
    operation = "account_webhook_delivery"
    account_id: int
    delivery_id: int
    # standard_webhook or discord.
    receiver_kind: str
    event_type: str
    attempt_count: int
    receiver_host: str
    delivered: bool
    response_status: int | None
    # AccountWebhookFailureReason; None when delivered.
    failure_reason: str | None
    # pending (a retry is scheduled), delivered or failed.
    status: str


class AccountWebhookDeliveryNotAttempted(LogEvent):
    level = logging.WARNING
    message = "An account's webhook secret or Discord webhook token does not open under this seed; its deliveries fail"
    operation = "account_webhook_delivery"
    account_id: int


class AccountDiscordWebhookSet(LogEvent):
    message = "Account Discord webhook set after a fresh passkey check"
    operation = "account_discord_webhook"
    account_id: int


class AccountDiscordOperatorAlertRepeatSet(LogEvent):
    message = "Operator account's alert reminder cadence set"
    operation = "account_discord_webhook"
    account_id: int
    repeat_hours: int


class AccountDiscordWebhookRemoved(LogEvent):
    message = "Account Discord webhook removed; its pending messages failed"
    operation = "account_discord_webhook"
    account_id: int


class AccountDiscordWebhookDeletedInDiscord(LogEvent):
    level = logging.WARNING
    message = "Discord answered 404, Unknown Webhook or Invalid Webhook Token: the account's Discord webhook is gone"
    operation = "account_discord_webhook"
    account_id: int
    response_status: int


class DiscordSendsPaused(LogEvent):
    level = logging.WARNING
    message = "Every account's Discord sends paused"
    operation = "account_discord_webhook"
    # global_rate_limit, rate_limit_without_json_body or invalid_request_budget (store.py).
    reason: str
    pause_seconds: int


class DiscordSendPauseUnavailable(LogEvent):
    level = logging.WARNING
    message = "Discord send pauses could not reach Redis; sends go on unpaused"
    operation = "account_discord_webhook"
    # read, pause or count.
    step: str
