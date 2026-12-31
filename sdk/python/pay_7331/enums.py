"""The closed sets of the API. Every member is a ``str`` equal to its value on the wire, so
``invoice.status == "paid"`` and ``invoice.status == InvoiceStatus.PAID`` are the same test. A response field typed
``InvoiceStatus | str`` holds the member, or the plain text of a value the API added after this release."""

from enum import Enum


class APIEnum(str, Enum):
    """``enum.StrEnum``, which Python 3.10 does not have: a member prints as its value."""

    def __str__(self) -> str:
        return self.value


class InvoiceStatus(APIEnum):
    # The payer still picks a coin and a network.
    AWAITING_ASSET = "awaiting_asset"
    AWAITING_PAYMENT = "awaiting_payment"
    # Money was seen and is not final yet.
    CONFIRMING = "confirming"
    # Less than asked is final; the payer can top it up.
    UNDERPAID = "underpaid"
    PAID = "paid"
    OVERPAID = "overpaid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class PaymentLinkStatus(APIEnum):
    OPEN = "open"
    # No slot is free now, but open invoices hold some and may expire unpaid.
    ALL_TAKEN = "all_taken"
    # Every slot is paid.
    SOLD_OUT = "sold_out"
    CLOSED = "closed"


class ScheduleStatus(APIEnum):
    ACTIVE = "active"
    # Makes no invoices; a period that starts while paused is never billed.
    PAUSED = "paused"
    CANCELLED = "cancelled"
    # Its own end was reached: the invoice count or the end date.
    COMPLETED = "completed"


class ScheduleInterval(APIEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    # On the start's day of the month, or the month's last day when it has fewer.
    MONTHLY = "monthly"


class EventType(APIEnum):
    """The events an account's webhook gets and ``pay.events`` lists."""

    INVOICE_PAYMENT_DETECTED = "invoice.payment_detected"
    # Monero only: the payment is not in a block yet.
    INVOICE_SEEN = "invoice.seen"
    # Monero only: a second node disagrees about the payment, so the invoice stays ``confirming``.
    INVOICE_PAYMENT_HELD = "invoice.payment_held"
    INVOICE_UNDERPAID = "invoice.underpaid"
    INVOICE_PAID = "invoice.paid"
    INVOICE_OVERPAID = "invoice.overpaid"
    INVOICE_EXPIRED = "invoice.expired"
    INVOICE_CANCELLED = "invoice.cancelled"
    INVOICE_SWEPT = "invoice.swept"
    INVOICE_SWEEP_FAILED = "invoice.sweep_failed"
    # Money reached the deposit address after the invoice was closed.
    INVOICE_LATE_PAYMENT = "invoice.late_payment"
    # Money in a coin the invoice did not ask for.
    INVOICE_STRAY_PAYMENT = "invoice.stray_payment"
    INVOICE_REFUNDED = "invoice.refunded"
    REFUND_WAITING_FOR_FLOAT = "refund.waiting_for_float"
    REFUND_NEEDS_OWNER = "refund.needs_owner"
    # A schedule made an invoice: send its ``url`` to the customer.
    SCHEDULE_INVOICE_CREATED = "schedule.invoice_created"
    DEPOSIT_ADDRESS_PAYMENT_RECEIVED = "deposit_address.payment_received"
    # Money in a coin the address does not take.
    DEPOSIT_ADDRESS_STRAY_PAYMENT = "deposit_address.stray_payment"
    DEPOSIT_ADDRESS_SWEPT = "deposit_address.swept"
    DEPOSIT_ADDRESS_SWEEP_FAILED = "deposit_address.sweep_failed"
    # Sent only by "Send test event" in Settings, with a message and nothing else.
    WEBHOOK_TEST = "webhook.test"


class ChainKind(APIEnum):
    EVM = "evm"
    MONERO = "monero"


class ChainStatus(APIEnum):
    """Whether payments on a network show up right now."""

    WORKING = "working"
    DELAYED = "delayed"


class SweepStatus(APIEnum):
    """How far the transfer from the deposit address to the receiver is."""

    PENDING = "pending"
    WAITING_FOR_FLOAT = "waiting_for_float"
    BROADCAST = "broadcast"
    MINED = "mined"
    FINAL = "final"
    FAILED = "failed"


class RefundStatus(APIEnum):
    PENDING = "pending"
    WAITING_FOR_FLOAT = "waiting_for_float"
    BROADCAST = "broadcast"
    MINED = "mined"
    FINAL = "final"
    FAILED = "failed"
    # Its transaction could not be proven either way; the gateway's operator settles it by hand.
    NEEDS_OWNER = "needs_owner"


class RefundUnavailableReason(APIEnum):
    NOT_OVERPAID = "not_overpaid"
    # The invoice pays the merchant's own address, so the merchant settles any excess with the payer.
    RECEIVER_SETTLES = "receiver_settles"
    PAYMENT_WINDOW_OPEN = "payment_window_open"
    BELOW_MINIMUM = "below_minimum"
    PRICE_UNAVAILABLE = "price_unavailable"
    UNKNOWN_SENDER = "unknown_sender"
    CONTRACT_SENDER = "contract_sender"
    REFUND_IN_PROGRESS = "refund_in_progress"
    ALREADY_REFUNDED = "already_refunded"


class StrayRefundHandling(APIEnum):
    """What becomes of money in a coin the invoice did not ask for."""

    # Goes back to its sender once final; see ``Invoice.refunds``.
    AUTOMATIC = "automatic"
    # Went to the receiver with the sweep.
    RECEIVER_SETTLES = "receiver_settles"
    OWNER_SETTLES = "owner_settles"
    BELOW_MINIMUM = "below_minimum"


class UncreditedReason(APIEnum):
    WRONG_COIN = "wrong_coin"


class SupportContactKind(APIEnum):
    EMAIL = "email"
    TELEGRAM = "telegram"
    URL = "url"
