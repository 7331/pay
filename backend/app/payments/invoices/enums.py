"""The invoice statuses and the other closed sets of the invoices domain."""

from enum import StrEnum


class InvoiceCreationChannel(StrEnum):
    """Who asked for an invoice, which decides its limits."""

    # A browser, signed in or not: the per-client-network open-invoice cap.
    WEB = "web"
    # An account's own server with an API token (2026-10-12): the per-account open-invoice cap instead of the
    # per-network one.
    API_TOKEN = "api_token"  # noqa: S105  # a channel name, not a secret
    # An account's invoice schedule, made by the watcher when a period comes due (payments/invoice_schedules,
    # 2026-10-21): the per-account cap, as an API token's; no client network made it.
    SCHEDULE = "schedule"


class InvoiceStatus(StrEnum):
    AWAITING_ASSET = "awaiting_asset"
    AWAITING_PAYMENT = "awaiting_payment"
    CONFIRMING = "confirming"
    UNDERPAID = "underpaid"
    PAID = "paid"
    OVERPAID = "overpaid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


# Paid in full or over: the deposit is swept.
# constant: crediting, accounting, webhooks and the SQL of link slots have to agree on what paid means
SETTLED_BY_PAYMENT_STATUSES = frozenset({InvoiceStatus.PAID, InvoiceStatus.OVERPAID})
# Nothing received yet: these expire and can be cancelled.
# constant: the clock, cancelling and the SQL of the open-invoice caps have to agree on what unpaid means
UNPAID_STATUSES = frozenset({InvoiceStatus.AWAITING_ASSET, InvoiceStatus.AWAITING_PAYMENT})
# The invoice's own money that may go back to its payers: the excess, or an amount that was not enough.
# constant: the payer's refund offer and the account's own refund have to agree on what can be refunded
REFUNDABLE_STATUSES = frozenset({InvoiceStatus.OVERPAID, InvoiceStatus.UNDERPAID})
# No payment is due any more: whatever the deposit holds should be swept (or is dust).
# constant: the invoice page and the reconciliation have to agree on when the payment window is over
PAYMENT_WINDOW_OVER_STATUSES = frozenset(
    {InvoiceStatus.PAID, InvoiceStatus.OVERPAID, InvoiceStatus.EXPIRED, InvoiceStatus.CANCELLED}
)


class InvoiceEventType(StrEnum):
    """Invoice and refund event types, kept as account events."""

    PAYMENT_DETECTED = "invoice.payment_detected"
    # XMR only: a pool transaction pays the subaddress; not in a block, so nothing changes yet.
    SEEN = "invoice.seen"
    # XMR only: a payment's check on a second node operator disagreed, so the invoice is held at `confirming`, nothing
    # credits, and the operator was told.
    PAYMENT_HELD = "invoice.payment_held"
    UNDERPAID = "invoice.underpaid"
    PAID = "invoice.paid"
    OVERPAID = "invoice.overpaid"
    EXPIRED = "invoice.expired"
    CANCELLED = "invoice.cancelled"
    SWEPT = "invoice.swept"
    SWEEP_FAILED = "invoice.sweep_failed"
    LATE_PAYMENT = "invoice.late_payment"
    # Final money in a coin the invoice did not ask for, seen while it was live; never counted (INC-001, 2026-10-11).
    STRAY_PAYMENT = "invoice.stray_payment"
    REFUNDED = "invoice.refunded"
    REFUND_WAITING_FOR_FLOAT = "refund.waiting_for_float"
    REFUND_NEEDS_OWNER = "refund.needs_owner"
    # An invoice schedule made this invoice for a period that came due (payments/invoice_schedules, 2026-10-21): the
    # account's server sends its customer the invoice's `url`, since Pay sends no email. Its data is the invoice,
    # whose `schedule_id` and `schedule_period_start` name the schedule and the period.
    SCHEDULED_INVOICE_CREATED = "schedule.invoice_created"


class FiatCurrency(StrEnum):
    """The fiat currencies an invoice, a quantity link or a schedule can be priced in."""

    USD = "USD"
    EUR = "EUR"


class InvoiceSweepStatus(StrEnum):
    """A sweep as an invoice shows it: ``final`` once its transfer is in a final block; while under way the status of
    the operation moving it; ``failed`` when that operation failed."""

    FINAL = "final"
    PENDING = "pending"
    WAITING_FOR_FLOAT = "waiting_for_float"
    BROADCAST = "broadcast"
    MINED = "mined"
    FAILED = "failed"


class RefundUnavailableReason(StrEnum):
    """Why ``refund_offer.is_available`` is false."""

    NOT_OVERPAID = "not_overpaid"
    # The invoice pays a receiver other than the operator: an excess or an underpaid amount is the receiver's to
    # settle; the operator float refunds only what was paid to the operator (2026-10-09).
    RECEIVER_SETTLES = "receiver_settles"
    # Underpaid and before expires_at: top-ups only for now (2026-10-09).
    PAYMENT_WINDOW_OPEN = "payment_window_open"
    BELOW_MINIMUM = "below_minimum"
    # No USD price right now, so the minimum cannot be checked: try again shortly, never "below the minimum"
    # (2026-10-13).
    PRICE_UNAVAILABLE = "price_unavailable"
    UNKNOWN_SENDER = "unknown_sender"
    CONTRACT_SENDER = "contract_sender"
    REFUND_IN_PROGRESS = "refund_in_progress"
    ALREADY_REFUNDED = "already_refunded"


class StrayRefundHandling(StrEnum):
    """What happens to money in a coin the invoice did not ask for. ``automatic`` goes back to its sender once final and
    then shows in ``refunds``, and ``receiver_settles`` went to the receiver's address with the sweep. ``owner_settles``
    came from a contract or an unknown sender, and ``below_minimum`` is too little to send back."""

    AUTOMATIC = "automatic"
    RECEIVER_SETTLES = "receiver_settles"
    OWNER_SETTLES = "owner_settles"
    BELOW_MINIMUM = "below_minimum"


class QRKind(StrEnum):
    """``payment`` encodes the EIP-681 URI; ``address`` only the deposit address, for wallets that read no more."""

    PAYMENT = "payment"
    ADDRESS = "address"


class ChainTransactionState(StrEnum):
    """Why a transaction hash has no transfers to read: no endpoint knows it, it is not in a block yet, or it is mined
    and reverted (receipt status 0: nothing moved)."""

    UNKNOWN = "unknown"
    NOT_MINED = "not_mined"
    FAILED = "failed"


class PaymentCheckOutcome(StrEnum):
    """What the payer's "I paid" check found. The deposit reread answers
    ``payment_counted``, ``payment_confirming``, ``wrong_coin_confirming``, ``wrong_coin_recorded`` or
    ``nothing_found``; a transaction hash says what the chain shows of that transaction."""

    # The invoice's coin into this deposit, final and counted.
    PAYMENT_COUNTED = "payment_counted"
    # The invoice's coin into this deposit, not final yet (or final and counted on the watcher's next tick).
    PAYMENT_CONFIRMING = "payment_confirming"
    # The invoice's coin into this deposit after the invoice closed: late money, never counted.
    PAYMENT_AFTER_CLOSE = "payment_after_close"
    # A listed coin the invoice did not ask for, final and recorded as stray money; the refund rules apply.
    WRONG_COIN_RECORDED = "wrong_coin_recorded"
    # A listed coin the invoice did not ask for, not final yet.
    WRONG_COIN_CONFIRMING = "wrong_coin_confirming"
    # A token the chain's list does not have, into this deposit: the seller sorts it out.
    UNLISTED_TOKEN = "unlisted_token"  # noqa: S105  # an outcome code, not a secret
    # The transaction moved nothing into this deposit (never says whether it paid another deposit).
    OTHER_ADDRESS = "other_address"
    TRANSACTION_FAILED = "transaction_failed"
    TRANSACTION_NOT_MINED = "transaction_not_mined"
    # A well-formed hash no endpoint of the chain knows: likely sent on another network.
    TRANSACTION_UNKNOWN = "transaction_unknown"
    # Not 0x and 64 hex digits: a Tron, Solana or Bitcoin id, or a typo.
    HASH_MALFORMED = "hash_malformed"
    NOTHING_FOUND = "nothing_found"


class MoneroCrossCheckState(StrEnum):
    """A Monero payment's check on a second node of another operator."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    # The second operator's copy disagrees: the invoice is held at `confirming` and the owner is told; nothing credits.
    MISMATCH = "mismatch"


class InvoiceErrorCode(StrEnum):
    """Why a request about an invoice fails: the answer's ``detail``."""

    # Below the asset's ``minimum_sweep_amount``: sweeping it would cost more gas than it brings.
    AMOUNT_BELOW_ASSET_MINIMUM = "amount_below_asset_minimum"
    # Worth less than ``PAY_MINIMUM_FIAT_INVOICE_AMOUNT``.
    AMOUNT_BELOW_MINIMUM = "amount_below_minimum"
    ASSET_ALREADY_PICKED = "asset_already_picked"
    # The invoice has no payment address until a coin is picked.
    ASSET_NOT_PICKED = "asset_not_picked"
    CALLBACK_URL_NEEDS_ACCOUNT = "callback_url_needs_account"
    # The coin is offered on several chains and the request names none.
    CHAIN_REQUIRED = "chain_required"
    CRYPTO_PRICE_NEEDS_ONE_ASSET = "crypto_price_needs_one_asset"
    # A contract that may not take the native coin; ``allow_contract_destination`` allows it.
    DESTINATION_IS_CONTRACT = "destination_is_contract"
    DESTINATION_IS_DEPOSIT_ADDRESS = "destination_is_deposit_address"
    DESTINATION_NOT_PAYABLE = "destination_not_payable"
    # Signed out, the receiver address must be pasted: there is no default receiver (2026-10-09).
    DESTINATION_REQUIRED = "destination_required"
    INVOICE_ALREADY_REFUNDED = "invoice_already_refunded"
    INVOICE_CANCELLED = "invoice_cancelled"
    # The time to pay ran out before a coin was picked.
    INVOICE_EXPIRED = "invoice_expired"
    INVOICE_HAS_PAYMENT = "invoice_has_payment"
    INVOICE_NOT_FOUND = "invoice_not_found"
    # ``replace_expired`` on an order whose expired invoice got money (a payment, late or stray money): a fresh invoice
    # could make the payer pay twice, so the account settles that one first (2026-10-21).
    INVOICE_NOT_REPLACEABLE = "invoice_not_replaceable"
    INVOICE_NOT_UNDERPAID = "invoice_not_underpaid"
    INVOICE_PAYMENT_UNDERWAY = "invoice_payment_underway"
    MONERO_WITH_OTHER_CHAINS = "monero_with_other_chains"
    NOTHING_TO_REFUND = "nothing_to_refund"
    QUOTE_BLOCKED_BY_REFUND = "quote_blocked_by_refund"
    # Only an open underpaid fiat invoice gets a fresh quote.
    QUOTE_NOT_REFRESHABLE = "quote_not_refreshable"
    REFUND_AMOUNT_TOO_LARGE = "refund_amount_too_large"
    REFUND_RECEIVER_PAID_DIRECTLY = "refund_receiver_paid_directly"
    # An underpaid amount can be asked back once the payment window has passed.
    REFUND_TOO_EARLY = "refund_too_early"
    REFUND_UNDERWAY = "refund_underway"
