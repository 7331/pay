"""Read types and inputs other domains and the watcher use with the invoices domain.

Invoice request bodies and the Invoice resource.

Amounts are decimal strings in both directions; ``underpayment_tolerance_percent`` also takes a JSON number (the owner
form sends one). Times are ISO 8601 UTC.

Typed log records of the invoices domain. Ids and public amounts only; never metadata or a client IP.
"""

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
import logging
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.accounts.enums import SupportContactKind
from app.payments.chains.enums import MoneroNetwork
from app.payments.chains.invoice_payment_terms import AccuracyPercent, InvoiceLifetimeSeconds
from app.payments.chains.models import AssetConfiguration, ChainAsset, InvoiceChain
from app.payments.invoices.enums import (
    ChainTransactionState,
    FiatCurrency,
    InvoiceStatus,
    InvoiceSweepStatus,
    PaymentCheckOutcome,
    RefundUnavailableReason,
    StrayRefundHandling,
)
from app.payments.invoices.metadata_bounds import MetadataBounds
from app.payments.invoices.private_view_key_requirement import PrivateViewKeyRequirement
from app.payments.invoices.request_time_bounds import RequestTimeBounds
from app.payments.settlements.enums import OperationStatus
from app.shared.control_character_refusal import ControlCharacterRefusal
from app.shared.logging import LogEvent
from app.shared.models import (
    ApiRequest,
    ApiResponse,
    IdentifierText,
    MultilineText,
    WebPageUrl,
)


class NewInvoice(BaseModel):
    """An invoice to make, as the public or the account route describes it (amounts already parsed)."""

    model_config = ConfigDict(frozen=True)

    # One chain, or several EVM chains the payer picks from (PLAN.md section 15); the first prices the invoice until the
    # pick.
    chain_keys: list[str]
    # True when the gateway chose ``chain_keys`` (every enabled EVM chain, when the request names no network): a chain
    # with none of ``assets``, or one whose RPC cannot be reached to check the destination, is left out instead of
    # refusing the invoice.
    defaulted_chains: bool = False
    amount: Decimal
    # USD, EUR or an asset symbol.
    currency: str
    # Each chain takes the ones it lists, except a chain in ``assets_by_chain``.
    assets: list[str]
    # The maker's exact coins per chain (PLAN.md section 15): a chain named here takes this list, whatever ``assets``
    # says; its keys are among ``chain_keys``.
    assets_by_chain: dict[str, list[str]] | None = None
    # Required: the public route has the payer paste it, the account route defaults it to the payout address.
    destination_address: str
    # The signed-in account making it; None when made signed out.
    account_id: int | None
    allow_contract_destination: bool = False
    note: str = ""
    order_id: str | None = None
    # The maker's payment window and accepted shortfall for every offered chain; None: each chain takes the account's
    # saved default for it, else the server's 30 minutes and 1%, resolved once when the
    # invoice is made (``invoice_payment_terms.py``).
    lifetime_seconds: int | None = None
    accuracy_percent: Decimal | None = None
    underpaid_open_until: datetime | None = None
    return_url: str | None = None
    # The payer's link after paying, over ``return_url`` (2026-10-21).
    success_url: str | None = None
    # The invoice's own receiver of its events (an account's only, checked by ``InvoiceCallbackUrlCheck``).
    callback_url: str | None = None
    metadata: dict[str, JsonValue] | None = None
    # Set only by payments/payment_links, which counts its slots over these.
    payment_link_id: str | None = None
    # Set only by payments/invoice_schedules: the schedule and the start of the period this invoice bills; the pair is
    # unique (``ux_invoices_invoice_schedule_id_period_start``).
    invoice_schedule_id: str | None = None
    invoice_schedule_period_start: datetime | None = None
    # With ``order_id``: an expired, unpaid invoice of that order is replaced by this new one instead of returned
    # (Cryptomus ``is_refresh``; PLAN.md section 4, 2026-10-21).
    replace_expired: bool = False


class InvoicePaymentTerms(BaseModel):
    """One chain's payment window and accepted shortfall on one invoice, as resolved when it was made."""

    model_config = ConfigDict(frozen=True)

    lifetime_seconds: int
    accuracy_percent: Decimal


class InvoiceOffer(BaseModel):
    """The chains and coins an invoice, quantity link or schedule offers, read from its request's
    ``accepted_assets``: ``NewInvoice``'s ``chain_keys``, ``defaulted_chains``, ``assets`` and ``assets_by_chain``."""

    model_config = ConfigDict(frozen=True)

    chain_keys: list[str]
    defaulted_chains: bool
    assets: list[str]
    assets_by_chain: dict[str, list[str]] | None


class InvoiceCallbackUrlChecker(Protocol):
    """Refuses a ``callback_url`` the account's webhooks could not send to, by the account webhook URL's rules (https, a
    public host) and with no account webhook, whose secret signs the callbacks."""

    async def check_invoice_callback_url(self, account_id: int, *, callback_url: str) -> None: ...


# Makes the checker on a session. Wired by app/lifespan from payments/account_webhooks, which sits above this domain
# (2026-10-21). A plain Callable, not a Protocol: ``InvoiceWiring`` is a pydantic model, which can check only that it is
# callable.
InvoiceCallbackUrlCheck = Callable[[AsyncSession], InvoiceCallbackUrlChecker]


class PaymentLinkInvoiceCounts(BaseModel):
    """One quantity link's invoices: those holding a slot and those
    paid in full or over."""

    model_config = ConfigDict(frozen=True)

    slots_held: int
    paid: int


class WatchedDeposit(BaseModel):
    """A deposit the watcher reads every tick, in the invoice's asset (and, for a token invoice, in the native coin:
    money in a coin the invoice did not ask for, INC-001)."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    deposit_address: str
    asset_symbol: str
    # None for the native coin.
    token_address: str | None
    latest_balance_base_units: int
    latest_reading_block_number: int | None
    # The credited gross and what finalized DepositSwept events moved out: a finalized rise shows through a sweep.
    received_base_units: int
    swept_base_units: int
    # A token invoice's native balance at the last reading; None for a native invoice (its own balance is that).
    latest_native_balance_base_units: int | None


class DepositBalances(BaseModel):
    """One watched deposit's balance at the finalized block and at latest."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    finalized_balance_base_units: int
    latest_balance_base_units: int
    # A token invoice's native balance at latest; None for a native invoice or when the read failed.
    latest_native_balance_base_units: int | None = None


class AttributedPayment(BaseModel):
    """A transfer into a watched deposit found in a token Transfer log or a native transaction."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    transaction_hash: str
    log_index: int
    transaction_index: int
    sender: str
    amount_base_units: int
    block_number: int
    block_hash: str
    block_timestamp: int


class AttributedStrayPayment(BaseModel):
    """Money into a live deposit in an asset its invoice did not ask for (INC-001, 2026-10-11): a token Transfer log,
    a native transaction, or (no transaction, no sender) a native rise no transaction explains. Never a payment."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    asset_symbol: str
    transaction_hash: str | None
    log_index: int
    transaction_index: int
    sender: str | None
    amount_base_units: int
    block_number: int
    block_hash: str
    block_timestamp: int


class FinalPaymentBlock(BaseModel):
    """Where a payment row ends up once its block is final (possibly moved there by a reorg)."""

    model_config = ConfigDict(frozen=True)

    block_number: int
    block_hash: str
    block_timestamp: int


class UnfinalPayment(BaseModel):
    """A payment (or stray payment) row whose block is not yet known final, with what finality needs to find its
    transfer again."""

    model_config = ConfigDict(frozen=True)

    payment_id: int
    invoice_id: str
    # The invoice's asset for a payment row, the row's own asset for a stray one.
    asset_symbol: str
    transaction_hash: str | None
    log_index: int
    sender: str | None
    amount_base_units: int
    block_number: int
    block_hash: str
    deposit_address: str
    # None for the native coin.
    token_address: str | None


class CanonicalTransactionPayments(BaseModel):
    """What one transaction pays one invoice in one asset on the canonical chain, read from its receipt once final;
    empty when the transaction is gone or reverted. It replaces every row of that transaction, invoice and asset."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    asset_symbol: str
    transaction_hash: str
    payments: list[AttributedPayment]


class RescannedDeposit(BaseModel):
    """Every configured asset's finalized balance of one deposit, from the rescan."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    balances_by_symbol: dict[str, int]


class DepositOnChain(BaseModel):
    model_config = ConfigDict(frozen=True)

    invoice_id: str
    deposit_address: str


class DepositInCreationOrder(DepositOnChain):
    """A deposit as the rescan pages through them: by its invoice's ``created_at``, then id."""

    created_at: datetime


class DepositCreationRange(BaseModel):
    """Deposits picked by when their invoice was made and whether it is closed; each rescan tier pages through one or
    more of these (2026-10-13). Every bound is optional: an empty range is every deposit of the chain."""

    model_config = ConfigDict(frozen=True)

    created_at_or_after: datetime | None = None
    created_before: datetime | None = None
    # True: closed invoices only; False: invoices not closed yet only; None: both.
    closed: bool | None = None


class DepositCreationPosition(BaseModel):
    """Where a page of ``DepositInCreationOrder`` ended: the keyset the next page starts after."""

    model_config = ConfigDict(frozen=True)

    created_at: datetime
    invoice_id: str


class TransactionTransfer(BaseModel):
    """Money one transaction moved: its native value, or one token ``Transfer`` log. ``asset_symbol`` is None for a
    token the chain's list does not have."""

    model_config = ConfigDict(frozen=True)

    recipient: str
    sender: str
    asset_symbol: str | None
    # None for the native coin.
    token_address: str | None
    # The Transfer log's index for a token; -1 for the native value.
    log_index: int
    amount_base_units: int


class ChainTransactionReading(BaseModel):
    """A transaction hash as the chain shows it (``ChainTransactionReader.read_chain_transaction``). The block fields
    and transfers are set only for a mined, successful one; ``final`` when its block is at or below the finalized head
    and still canonical."""

    model_config = ConfigDict(frozen=True)

    transaction_hash: str
    state: ChainTransactionState
    final: bool = False
    block_number: int = 0
    block_hash: str = ""
    block_timestamp: int = 0
    transaction_index: int = 0
    finalized_block_number: int = 0
    transfers: list[TransactionTransfer] = []


class PaymentCheckResult(BaseModel):
    """What one "I paid" check found: the outcome and, where the payer's copy names them, the coin and its amount."""

    model_config = ConfigDict(frozen=True)

    outcome: PaymentCheckOutcome
    asset_symbol: str | None = None
    amount_base_units: int | None = None


class DepositRecoveryRequest(BaseModel):
    """A deposit to find again (``recover-deposit``): typed in, or one ``invoice_create`` log line (``InvoiceCreated``)
    with the deposit and destination it names."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    invoice_id: str
    chain_key: str
    destination_address: str
    # The address the log line named; None when typed in by hand.
    deposit_address: str | None = None


class RecoveredDepositBalance(BaseModel):
    """One configured asset's balance at a recovered deposit, at ``latest``."""

    model_config = ConfigDict(frozen=True)

    asset_symbol: str
    # None for the native coin.
    token_address: str | None
    decimals: int
    # None when the read failed (the asset's contract reverted).
    balance_base_units: int | None


class RecoveredDeposit(BaseModel):
    """A deposit found again from its invoice id, destination and ``PAY_INVOICE_SALT_SEED`` (``recover-deposit``)."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    chain_key: str
    factory_address: str
    destination_address: str
    deposit_address: str
    # The address the invoice's log line named, when read from a log. Another address means another seed, or an
    # invoice made before the seed (its salt was random and is only in Postgres and the backups).
    logged_deposit_address: str | None
    balances: list[RecoveredDepositBalance]
    # Shown to the operator only, to sweep by hand; kept out of reprs.
    invoice_salt: bytes = Field(repr=False)
    # ``sweepToDestination(salt, destination, tokens)``, listing every token with a balance; the salt is in it.
    sweep_token_addresses: list[str]
    sweep_call_data: bytes = Field(repr=False)


class InvoiceSettlementState(BaseModel):
    """What reconcile needs of one invoice: whether it still takes payments and how its sweep stands."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    status: str
    # Closed, or paid, overpaid, expired or cancelled: money in its deposit should be on its way out.
    payment_window_over: bool
    sweep_blocked: bool
    deposit_address: str
    asset_symbol: str | None
    received_base_units: int


class SenderLessStrayPayment(BaseModel):
    """Stray money with no sender (a contract sent it, or the watcher's block scan could not reach it): the owner
    settles it (`owner_settles`) until `record-stray-payment-from-transaction` attributes it."""

    model_config = ConfigDict(frozen=True)

    stray_payment_id: int
    invoice_id: str
    asset_symbol: str
    amount_base_units: int
    block_number: int
    final: bool


class StraySenderRefundable(BaseModel):
    """What one sender may get back in one stray asset: its final stray money minus refunds that moved or may move."""

    model_config = ConfigDict(frozen=True)

    sender: str | None
    sender_has_code: bool
    asset: AssetConfiguration
    refundable_base_units: int


class DeferredAutomaticRefund(BaseModel):
    model_config = ConfigDict(frozen=True)

    invoice_id: str
    deferred_since: datetime


ADDRESS_PATTERN = r"^0x[0-9a-fA-F]{40}$"
DECIMAL_TEXT_PATTERN = r"^[0-9]+(\.[0-9]+)?$"
# Room for the whole asset list of chains.toml (10 on Polygon, 2026-10-11) and a few more.
MAXIMUM_INVOICE_ASSETS = 16
# Every enabled EVM chain, with room for more.
MAXIMUM_OFFERED_CHAINS = 8
# The asset symbol columns are 16 characters.
AssetSymbol = Annotated[str, Field(min_length=1, max_length=16)]
# The chain key columns are 32 characters.
ChainId = Annotated[str, Field(min_length=1, max_length=32)]
# The networks offered, in order, each with its exact coins (at least one) or null for the network's default coins.
AcceptedAssets = Annotated[
    dict[ChainId, Annotated[list[AssetSymbol], Field(min_length=1, max_length=MAXIMUM_INVOICE_ASSETS)] | None],
    Field(min_length=1, max_length=MAXIMUM_OFFERED_CHAINS),
]
ACCEPTED_ASSETS_DESCRIPTION = (
    "The networks the payer picks from, in order, each with its coins, or null for the network's default coins: the"
    " account's saved ones, or on a coin-priced invoice that coin. Left out or null, every enabled EVM network with its"
    " default coins. A coin-priced invoice takes exactly one network and that one coin."
)

# Room for an order's ids and a few short labels, near Stripe's metadata limits
# (https://docs.stripe.com/api/metadata): every key and value travels in each webhook of the invoice. ``MetadataBounds``
# holds the limits on the values.
MAXIMUM_METADATA_KEYS = 50
MAXIMUM_METADATA_KEY_LENGTH = 40

MetadataKey = Annotated[str, Field(min_length=1, max_length=MAXIMUM_METADATA_KEY_LENGTH), ControlCharacterRefusal()]
# The account's own keys and values, sent back on its reads and webhooks only; never shown to the payer.
InvoiceMetadata = Annotated[
    dict[MetadataKey, JsonValue],
    Field(max_length=MAXIMUM_METADATA_KEYS),
    MetadataBounds(),
]

# A time a request sets (an underpaid invoice's last day, a schedule's start or end).
RequestTime = Annotated[datetime, RequestTimeBounds()]


class InvoicePriceRequest(ApiRequest):
    """What an invoice asks: an amount in ``USD`` or ``EUR``, or in a coin by its symbol (in any case)."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: str = Field(min_length=3, max_length=16)


class CreateInvoiceRequest(ApiRequest):
    price: InvoicePriceRequest
    accepted_assets: AcceptedAssets | None = Field(default=None, description=ACCEPTED_ASSETS_DESCRIPTION)
    destination_address: str | None = Field(default=None, pattern=ADDRESS_PATTERN)
    allow_contract_destination: bool = False
    note: MultilineText = Field(default="", max_length=500)
    order_id: IdentifierText | None = Field(default=None, min_length=1, max_length=128)
    # The payment window and the accepted shortfall, for every chain the invoice offers. Left out (or null), each chain
    # takes the account's saved default for it, else the server's (30 minutes, 1%), fixed on the invoice when it is made.
    lifetime_seconds: InvoiceLifetimeSeconds | None = None
    underpayment_tolerance_percent: AccuracyPercent | None = None
    underpaid_open_until: RequestTime | None = None
    # Back to the shop (Cryptomus ``url_return``): the payer page's back button before paying, and its link after
    # paying when ``success_url`` is left out.
    return_url: WebPageUrl | None = None
    # The payer page's link once paid (Cryptomus ``url_success``).
    success_url: WebPageUrl | None = None
    # This invoice's events, signed with the account webhook's secret, beside the account webhook (Cryptomus
    # ``url_callback``). The account webhook URL's rules; 409 ``webhook_not_set`` with no account webhook.
    callback_url: str | None = Field(default=None, min_length=1, max_length=2048)
    metadata: InvoiceMetadata | None = None
    # With ``order_id``: an expired invoice of that order with no money on it is replaced by a new one (new id, new
    # deposit address, this request's terms) instead of being returned (Cryptomus ``is_refresh``).
    replace_expired: bool = False


class PublicInvoicePriceRequest(ApiRequest):
    """What a public invoice asks, in USD only."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: Literal[FiatCurrency.USD]


class CreatePublicInvoiceRequest(ApiRequest):
    """`/`'s one-tap invoice: a USD amount in the coins the maker ticked on each network, or with no
    ``accepted_assets`` in every coin of every enabled EVM network with a deposit factory. Signed out the receiver
    address is required; signed in it defaults to the account's payout address. No webhook, no metadata, no order
    id."""

    price: PublicInvoicePriceRequest
    accepted_assets: AcceptedAssets | None = Field(
        default=None,
        description="The networks the payer picks from, in order, each with its coins, or null for every coin of the"
        " network. Left out or null, every enabled EVM network with every coin.",
    )
    destination_address: str | None = Field(default=None, pattern=ADDRESS_PATTERN)
    note: MultilineText = Field(default="", max_length=500)


class ChoosePaymentOptionRequest(ApiRequest):
    """The payer's pick: a coin on a network. ``chain_id`` may be left out only when the coin is offered on one
    network."""

    chain_id: str | None = Field(default=None, max_length=32)
    asset_symbol: AssetSymbol


class RefundRequestRequest(ApiRequest):
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    signature: str = Field(pattern=r"^0x[0-9a-fA-F]{130}$")


class AccountRefundRequest(ApiRequest):
    # The payer to refund: an address that sent money to the invoice.
    to_address: str = Field(pattern=ADDRESS_PATTERN)
    # In the invoice's coin.
    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)


class InvoicePrice(ApiResponse):
    """What was asked: an amount in ``USD`` or ``EUR``, or in a coin by its symbol. ``amount`` is null only for a coin the
    gateway no longer lists."""

    amount: str | None
    currency: str


class EstimatedValue(ApiResponse):
    """What is asked is worth this in USD and EUR; the one it is priced in is exact, any other null while no feed
    answers."""

    usd: str | None
    eur: str | None


class PaymentOption(ApiResponse):
    """One coin on one chain an invoice or link offers, with what it would ask now (not a quote); ``amount`` is null
    when that chain's feeds do not answer, which leaves the chain's other options and every other chain's alone. Never
    an address."""

    chain: InvoiceChain
    asset: ChainAsset
    amount: str | None


class InvoiceQuote(ApiResponse):
    asset_price_usd: str
    expires_at: datetime


class InvoicePublicPayment(ApiResponse):
    transaction_hash: str | None
    # Null on Monero, which hides the sender.
    from_address: str | None
    amount: str
    block_number: int
    is_final: bool


class InvoiceSweep(ApiResponse):
    """A final sweep is one asset's DepositSwept event; a sweep under way or failed moves whatever the deposit holds,
    so its ``asset_symbol`` and ``amount`` are null."""

    transaction_hash: str | None
    asset_symbol: str | None
    amount: str | None
    status: InvoiceSweepStatus


class InvoiceRefund(ApiResponse):
    transaction_hash: str | None
    to_address: str | None
    # The invoice's asset, or a stray payment's when one was sent back.
    asset_symbol: str | None
    amount: str
    status: OperationStatus


class InvoicePublicStrayPayment(ApiResponse):
    """Money in an asset the invoice did not ask for, seen while it was live: never counted, swept to the receiver with
    the rest. ``from_address`` and ``transaction_hash`` are null when no transaction explains it (a contract sent
    it)."""

    asset_symbol: str
    amount: str
    from_address: str | None
    transaction_hash: str | None
    block_number: int
    is_final: bool
    # Everything in its asset up to and including it has reached the receiver.
    is_swept: bool
    # Sent back by itself, or who settles it.
    refund_handling: StrayRefundHandling


class RefundOfferSender(ApiResponse):
    from_address: str
    amount: str


class InvoiceRefundOffer(ApiResponse):
    is_available: bool
    # Null when a refund is available.
    unavailable_reason: RefundUnavailableReason | None
    senders: list[RefundOfferSender]


class InvoiceSellerSupportContact(ApiResponse):
    """How the payer reaches the seller: never the username."""

    # Members named one by one, so the API document lists the values on this field.
    kind: Literal[SupportContactKind.EMAIL, SupportContactKind.TELEGRAM, SupportContactKind.URL]
    display_text: str
    # `mailto:...`, `https://t.me/name` or an https link.
    href: str


class InvoicePublicResponse(ApiResponse):
    id: str
    url: str
    status: InvoiceStatus
    # The account took an underpaid amount as paid in full.
    is_partial_payment_accepted: bool
    # Money arrived after the invoice was closed.
    has_late_payment: bool
    # A sweep failed and the operator looks into it before another is tried.
    is_sweep_blocked: bool
    # The network and coin it is paid in: both null until the payer picks one of `payment_options`, for good on an
    # invoice that ended before the pick.
    chain: InvoiceChain | None
    asset: ChainAsset | None
    # Every coin on every network still to pick from, with its estimate, while the invoice is `awaiting_asset`; empty
    # once picked.
    payment_options: list[PaymentOption]
    deposit_address: str | None
    amount_due: str | None
    amount_received: str | None
    amount_remaining: str | None
    price: InvoicePrice
    estimated_value: EstimatedValue
    quote: InvoiceQuote | None
    note: str
    return_url: str | None
    # The link after paying; the page falls back to ``return_url`` when null.
    success_url: str | None
    expires_at: datetime | None = Field(
        description="When the payment window closes. On an invoice whose payer still picks among several networks it"
        " is provisional (the longest window offered) and restarts with the picked network's window on the pick."
    )
    underpaid_open_until: datetime | None
    payment_uri: str | None
    payments: list[InvoicePublicPayment]
    sweeps: list[InvoiceSweep]
    refunds: list[InvoiceRefund]
    refund_offer: InvoiceRefundOffer
    stray_payments: list[InvoicePublicStrayPayment]
    # A Monero invoice with a pool transaction paying its subaddress, not in a block yet: the payer page says "Seen".
    # Never credited; false on every EVM invoice.
    is_payment_seen: bool
    # A Monero invoice's confirmations of its best payment (its newest credited one, 0 while nothing is credited) and
    # the count at which money moves; both null on every EVM invoice, and until the payer picks.
    confirmations: int | None
    required_confirmations: int | None
    # The invoice's account's support contact; null for a signed-out invoice or an account that set none.
    seller_support_contact: InvoiceSellerSupportContact | None
    created_at: datetime
    updated_at: datetime


class InvoiceAccountResponse(InvoicePublicResponse):
    destination_address: str
    order_id: str | None
    metadata: dict[str, JsonValue] | None
    underpayment_tolerance_percent: str = Field(
        description="The accepted shortfall in percent. On an invoice whose payer still picks among several networks"
        " it is provisional (the first network's) and becomes the picked network's on the pick."
    )
    # The quantity link a payer made it from; null for every other invoice.
    payment_link_id: str | None
    # The schedule that made it and the start of the period it bills; null for every other invoice.
    schedule_id: str | None
    schedule_period_start: datetime | None
    # When it became paid or overpaid, or was accepted as partially paid; null before that.
    paid_at: datetime | None
    # Its own receiver of its events, if it was made with one.
    callback_url: str | None
    # The expired invoice of the same order this one replaced, and the one that replaced this.
    replaces_invoice_id: str | None
    replaced_by_invoice_id: str | None


class InvoicePageResponse(ApiResponse):
    items: list[InvoiceAccountResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None


class RefundOfferItemResponse(ApiResponse):
    # The payer the refund goes back to, whose wallet signs ``message``.
    to_address: str
    amount: str
    asset_symbol: str
    nonce: str
    message: str
    expires_at: datetime


class RefundOfferListResponse(ApiResponse):
    """Every offer at once: ``next_cursor`` is always null."""

    items: list[RefundOfferItemResponse]
    next_cursor: str | None


class PaymentCheckRequest(ApiRequest):
    """The payer's "I paid": without ``transaction_hash`` the deposit is reread; with it, that
    transaction is looked up. Any text up to 200 characters: one that is not an EVM hash is the outcome
    ``hash_malformed``, not a refusal, so the page can say what it looks like instead."""

    transaction_hash: str | None = Field(default=None, max_length=200)


class PaymentCheckResponse(ApiResponse):
    """What the check found; the coin and amount the copy names (null where it names none); the invoice as it now
    stands."""

    outcome: PaymentCheckOutcome
    asset_symbol: str | None
    amount: str | None
    invoice: InvoicePublicResponse


class MoneroChainSummary(ApiResponse):
    """An enabled Monero chain an account can set a wallet on."""

    id: str
    name: str
    network: MoneroNetwork


class MoneroWallet(ApiResponse):
    """The account's active wallet of one Monero chain; never the view key."""

    chain_id: str
    primary_address: str
    network: MoneroNetwork
    confirmed_lookahead_minor_count: int
    # Allocated minors past the highest one with an output seen in a block.
    unreceived_minor_gap: int
    # True once the gap reached the warning (the confirmed lookahead less 50): `/activity` shows the widening line.
    has_lookahead_warning: bool
    created_at: datetime


class MoneroWalletSettingsResponse(ApiResponse):
    """``GET`` and ``PUT /account/monero-wallet`` and ``POST /account/monero-wallet/lookahead-confirmations``."""

    monero_chains: list[MoneroChainSummary]
    wallet: MoneroWallet | None


class MoneroWalletChangeOptionsRequest(ApiRequest):
    """``POST /account/monero-wallet/change-options``: the wallet the passkey check approves; the ``PUT`` that carries
    the assertion must name the same one."""

    chain_id: str = Field(min_length=1, max_length=32)
    primary_address: str = Field(min_length=1, max_length=106)


class SetMoneroWalletRequest(ApiRequest):
    """``PUT /account/monero-wallet``: the wallet and ``credential.toJSON()`` of the passkey check from ``POST
    /account/monero-wallet/change-options``."""

    chain_id: str = Field(min_length=1, max_length=32)
    # A standard primary address is 95 base58 characters. Only bounded here: the sidecar judges length, checksum and
    # network, so every wrong address is one refusal, `monero_address_invalid`.
    primary_address: str = Field(min_length=1, max_length=106)
    private_view_key: Annotated[SecretStr, PrivateViewKeyRequirement()]
    credential: dict[str, JsonValue]


class ConfirmMoneroLookaheadRequest(ApiRequest):
    """``POST /account/monero-wallet/lookahead-confirmations``: the receiver ran ``set subaddress-lookahead 50:1000``
    in this chain's wallet."""

    chain_id: str = Field(min_length=1, max_length=32)


class InvoiceCreated(LogEvent):
    """On EVM with the deposit and destination (both public on chain, never the salt or seed): ``app.cli
    recover-deposit --from-log`` re-derives each salt from these lines if Postgres is lost (PLAN.md section 3,
    2026-10-12). On Monero with the wallet id and subaddress minor instead, never an address: a subaddress links a
    payer to a receiver's wallet, and there is no deposit to recover (recover-deposit skips lines with no deposit)."""

    message = "Invoice created"
    operation = "invoice_create"
    invoice_id: str
    chain_key: str
    deposit_address: str | None = None
    destination_address: str | None = None
    monero_wallet_id: int | None = None
    subaddress_minor: int | None = None


class InvoiceDepositDerived(LogEvent):
    """The deposit of an invoice that offered several chains, derived at the payer's pick (PLAN.md section 15): the
    same facts ``InvoiceCreated`` names for one chain, so ``app.cli recover-deposit --from-log`` finds the deposit
    again (deposit_recovery_service.py reads both operations). Never the salt or seed."""

    message = "Invoice deposit derived at the payer's pick"
    operation = "invoice_deposit_derive"
    invoice_id: str
    chain_key: str
    deposit_address: str
    destination_address: str


class InvoiceRefreshed(LogEvent):
    """An expired, unpaid invoice of an order replaced by a new one (``replace_expired``, 2026-10-21); the new one's
    own ``InvoiceCreated`` line names its deposit. Ids only, never the order id."""

    message = "Expired invoice refreshed into a new one"
    operation = "invoice_refresh"
    invoice_id: str
    refreshed_from_invoice_id: str


class InvoiceStatusChanged(LogEvent):
    message = "Invoice status changed"
    operation = "invoice_status"
    invoice_id: str
    previous_status: str
    status: str


class LatePaymentFound(LogEvent):
    message = "Money found on a closed invoice or in an asset it did not ask for"
    operation = "invoice_late_payment"
    invoice_id: str
    asset_symbol: str
    # The part of the held balance the invoice had not counted (credited or recorded stray money).
    late_base_units: str


class OverpayRefundRecorded(LogEvent):
    message = "Overpay excess sent back to its sender automatically once final"
    operation = "invoice_auto_refund"
    invoice_id: str
    operation_id: int


class StrayRefundRecorded(LogEvent):
    message = "Money in an asset the invoice did not ask for sent back to its sender automatically once final"
    operation = "invoice_stray_auto_refund"
    invoice_id: str
    operation_id: int
    asset_symbol: str


class AutomaticRefundDeferred(LogEvent):
    level = logging.WARNING
    message = "Automatic refund not decided for want of a price; the watcher decides it again every tick"
    operation = "invoice_auto_refund_deferred"
    invoice_id: str
    asset_symbols: str


class AutomaticRefundDecidedAfterDeferral(LogEvent):
    message = "Deferred automatic refund decided once a price was readable"
    operation = "invoice_auto_refund_deferred"
    invoice_id: str
    deferred_seconds: int


class StrayPaymentRecordedFromTransaction(LogEvent):
    message = "Stray payment recorded by the operator from a transaction hash"
    operation = "invoice_stray_payment_from_transaction"
    invoice_id: str
    transaction_hash: str
    asset_symbol: str


class SenderLessStrayRowAttributed(LogEvent):
    message = "Stray money recorded with no sender attributed to a proven transaction"
    operation = "invoice_stray_payment_from_transaction"
    invoice_id: str
    asset_symbol: str
    absorbed_base_units: str


class StrayPaymentFinal(LogEvent):
    message = "Final money in an asset the invoice did not ask for; shown, never counted"
    operation = "invoice_stray_payment"
    invoice_id: str


class InvoicePaymentChecked(LogEvent):
    message = "The payer's I-paid check answered"
    operation = "invoice_payment_check"
    invoice_id: str
    outcome: str
    # Whether the payer pasted a transaction hash; never the hash or anything else from the request body.
    with_transaction_hash: bool


class MoneroPaymentCredited(LogEvent):
    message = "A Monero output in a block, agreed by a second node operator, was credited to its invoice"
    operation = "monero_credit"
    invoice_id: str
    monero_payment_id: int


class MoneroPaymentUncredited(LogEvent):
    level = logging.WARNING
    message = "A credited Monero output's block left the chain (a reorg); its credit was taken back"
    operation = "monero_credit"
    invoice_id: str
    monero_payment_id: int


class MoneroLatePaymentCredited(LogEvent):
    level = logging.WARNING
    message = "A Monero output reached a closed invoice; it is marked late and the account told, nothing else changes"
    operation = "monero_credit"
    invoice_id: str
    monero_payment_id: int


class MoneroPaymentHeld(LogEvent):
    level = logging.WARNING
    message = "A Monero output's check on a second node operator disagreed; the invoice is held at confirming"
    operation = "monero_credit"
    invoice_id: str


class PublicInvoiceCapacityRefused(LogEvent):
    """A public invoice refused because a chain it offers already has ``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN``
    public invoices waiting for a coin or a payment: a flood, or a cap set too low. Never the client network."""

    level = logging.WARNING
    message = "Public invoice refused: the chain's public invoice capacity is reached"
    operation = "invoice_create"
    chain_key: str
    waiting_public_invoice_count: int
