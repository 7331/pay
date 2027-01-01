"""Closed sets of the account webhook domain."""

from enum import StrEnum

from app.payments.account_events.enums import AccountEventType
from app.payments.invoices.enums import InvoiceEventType
from app.payments.static_deposit_addresses.enums import StaticDepositAddressEventType

# Every invoice and deposit address event is stored as an account event, and reading one whose type is not an
# AccountEventType fails. Those enums sit in domains above account_events, so the cover is checked here, the first
# domain that sees all three.
if UNCOVERED_ACCOUNT_EVENT_TYPES := {*InvoiceEventType, *StaticDepositAddressEventType} - set(AccountEventType):
    raise RuntimeError(f"AccountEventType lacks {sorted(UNCOVERED_ACCOUNT_EVENT_TYPES)}")


class AccountWebhookReceiverKind(StrEnum):
    """Where a delivery goes (2026-10-13): the account's signed Standard Webhooks URL, its Discord channel webhook, or
    the invoice's own callback URL. One account event is queued at most once per kind."""

    STANDARD_WEBHOOK = "standard_webhook"
    DISCORD = "discord"
    # An invoice's own ``callback_url`` (2026-10-21): the invoice's events, signed like the account's webhook with its
    # secret, beside it. At most 16 characters (the column).
    INVOICE_CALLBACK = "invoice_callback"


class WebhookMessageIDPrefix(StrEnum):
    """What a stored ``webhook_message_id`` starts with, before the account event's public id or a test's random part.
    Saved in every row, so a value never changes."""

    # The account webhook's own message: the event's public id as it is.
    EVENT = ""
    # Every test the webhook is sent starts with it (the docs promise that marker).
    TEST = "test_"
    DISCORD_EVENT = "discord_"
    DISCORD_TEST = "discord_test_"
    # Keeps an invoice callback's row unique beside the webhook's own; taken off again before it is sent.
    INVOICE_CALLBACK = "callback_"


class AccountWebhookDeliveryStatus(StrEnum):
    # Due at `next_attempt_at` (or out on an attempt until then).
    PENDING = "pending"
    # A 2xx came back.
    DELIVERED = "delivered"
    # The retry schedule ran out, or the webhook was removed; "Resend" queues it again.
    FAILED = "failed"


class AccountWebhookFailureReason(StrEnum):
    # A non-2xx answer; `last_response_status` has it. A 3xx is one too: redirects are never followed.
    HTTP_STATUS = "http_status"
    TIMEOUT = "timeout"
    CONNECTION_FAILED = "connection_failed"
    UNRESOLVABLE_HOST = "unresolvable_host"
    # The host resolved to a loopback, private, link-local or other non-global address (SSRF guard).
    ADDRESS_NOT_PUBLIC = "address_not_public"
    # The account removed its webhook (or Discord webhook) while this was pending.
    NO_WEBHOOK = "no_webhook"
    # Discord answered 429: retried after its `retry_after`, outside the retry schedule, until the schedule's span
    # from when it was queued has passed (then failed).
    RATE_LIMITED = "rate_limited"
    # Discord answered 404, or JSON code 10015 (Unknown Webhook) or 50027 (Invalid Webhook Token): the webhook (or its
    # thread) was deleted in Discord or its token is wrong. Nothing more is sent to it until the account sets a Discord
    # webhook again.
    DISCORD_WEBHOOK_DELETED = "discord_webhook_deleted"
    # Discord answered 400 to this message's body: never retried, so it can't hold the account's later messages.
    DISCORD_MESSAGE_INVALID = "discord_message_invalid"
    # Discord answered JSON code 220001: the webhook's channel is a forum or media channel, which takes a message only
    # into a thread (`thread_id` in the pasted URL). Never retried, like any other 400.
    DISCORD_THREAD_REQUIRED = "discord_thread_required"
    # The webhook receiver answered 410 Gone: Standard Webhooks says it wants no more, so the account's webhook is
    # disabled and its pending deliveries fail; setting the URL again turns it back on.
    RECEIVER_GONE = "receiver_gone"


class AccountDiscordWebhookStatus(StrEnum):
    ACTIVE = "active"
    # Discord answered 404, Unknown Webhook or Invalid Webhook Token (AccountWebhookFailureReason.
    # DISCORD_WEBHOOK_DELETED): sending stopped.
    DELETED_IN_DISCORD = "deleted_in_discord"


# Each value has a sample in sample_webhook_events.py.
class WebhookTestEventType(StrEnum):
    """What "Send test event" can send: ``webhook.test`` (a message), or a sample of each event an EVM invoice of an
    account or a deposit address can get. Left out: the Monero-only
    ``invoice.seen`` and ``invoice.payment_held``, and the refund events, which only invoices paying the operator's
    own address get."""

    WEBHOOK_TEST = "webhook.test"
    INVOICE_PAYMENT_DETECTED = InvoiceEventType.PAYMENT_DETECTED.value
    INVOICE_UNDERPAID = InvoiceEventType.UNDERPAID.value
    INVOICE_PAID = InvoiceEventType.PAID.value
    INVOICE_OVERPAID = InvoiceEventType.OVERPAID.value
    INVOICE_EXPIRED = InvoiceEventType.EXPIRED.value
    INVOICE_CANCELLED = InvoiceEventType.CANCELLED.value
    INVOICE_SWEPT = InvoiceEventType.SWEPT.value
    INVOICE_SWEEP_FAILED = InvoiceEventType.SWEEP_FAILED.value
    INVOICE_LATE_PAYMENT = InvoiceEventType.LATE_PAYMENT.value
    INVOICE_STRAY_PAYMENT = InvoiceEventType.STRAY_PAYMENT.value
    SCHEDULE_INVOICE_CREATED = InvoiceEventType.SCHEDULED_INVOICE_CREATED.value
    DEPOSIT_ADDRESS_PAYMENT_RECEIVED = StaticDepositAddressEventType.PAYMENT_RECEIVED.value
    DEPOSIT_ADDRESS_STRAY_PAYMENT = StaticDepositAddressEventType.STRAY_PAYMENT.value
    DEPOSIT_ADDRESS_SWEPT = StaticDepositAddressEventType.SWEPT.value
    DEPOSIT_ADDRESS_SWEEP_FAILED = StaticDepositAddressEventType.SWEEP_FAILED.value


class AccountWebhookErrorCode(StrEnum):
    """Why a request about an account webhook fails: the answer's ``detail``."""

    # Setting a Discord webhook another account already has: Discord limits per webhook (2026-10-13).
    DISCORD_WEBHOOK_IN_USE = "discord_webhook_in_use"
    # A test message while the account has no Discord webhook, or one Discord deleted.
    DISCORD_WEBHOOK_NOT_SET = "discord_webhook_not_set"
    # Not https://discord.com/api/webhooks/<id>/<token>, optionally with ?thread_id=<thread id>.
    DISCORD_WEBHOOK_URL_INVALID = "discord_webhook_url_invalid"
    # Setting the alert reminder cadence on an account that is not the operator's: no other gets alerts.
    NOT_OPERATOR_ACCOUNT = "not_operator_account"
    WEBHOOK_DELIVERY_NOT_FOUND = "webhook_delivery_not_found"
    # A test event or resend while the receiver's 410 Gone keeps the webhook disabled; setting the URL again turns it
    # back on.
    WEBHOOK_DISABLED = "webhook_disabled"
    # A secret rotation or test event while the account has no webhook.
    WEBHOOK_NOT_SET = "webhook_not_set"
