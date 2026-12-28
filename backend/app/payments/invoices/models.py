"""What the invoices domain takes in and gives out. Amounts are decimal strings and times are ISO 8601 UTC."""

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.accounts.enums import SupportContactKind
from app.payments.accounts.models import SellerSupportContact
from app.payments.chains.enums import MoneroNetwork
from app.payments.chains.invoice_payment_terms import AccuracyPercent, InvoiceLifetimeSeconds
from app.payments.chains.models import AssetConfiguration, ChainAsset, ChainConfiguration, InvoiceChain
from app.payments.invoices.enums import (
    FiatCurrency,
    InvoiceStatus,
    InvoiceSweepStatus,
    PaymentCheckOutcome,
    RefundUnavailableReason,
    StrayRefundHandling,
)
from app.payments.invoices.request_value_bounds import InvoiceMetadata, MoneroPrivateViewKey, RequestTime
from app.payments.invoices.tables import (
    DepositSweepEvent,
    Invoice,
    InvoicePayment,
    InvoiceStrayPayment,
    MoneroPayment,
)
from app.payments.price_quotes.models import ChainPrices, QuoteValue
from app.payments.settlements.enums import OperationStatus
from app.payments.settlements.models import OperationValue
from app.shared.models import (
    APIRequest,
    APIResponse,
    IdentifierText,
    MultilineText,
    WebPageURL,
)


class InvoiceOffer(BaseModel):
    """The chains and coins an invoice, quantity link or schedule offers, read from its request's
    ``accepted_assets``."""

    model_config = ConfigDict(frozen=True)

    # One chain, or several EVM chains the payer picks from; the first prices the invoice until the
    # pick.
    chain_keys: list[str]
    # Each chain takes the ones it lists, except a chain in ``assets_by_chain``.
    assets: list[str]
    # The maker's exact coins per chain: a chain named here takes this list, whatever ``assets``
    # says; its keys are among ``chain_keys``.
    assets_by_chain: dict[str, list[str]] | None = None
    # True when the gateway chose ``chain_keys`` (every enabled EVM chain, when the request names no network): a chain
    # with none of ``assets``, or one whose RPC cannot be reached to check the destination, is left out instead of
    # failing the invoice.
    defaulted_chains: bool = False


class NewInvoice(BaseModel):
    """An invoice to make, as the public or the account route describes it (amounts already parsed)."""

    model_config = ConfigDict(frozen=True)

    offer: InvoiceOffer
    amount: Decimal
    # USD, EUR or an asset symbol.
    currency: str
    # Required: the public route has the payer paste it, the account route defaults it to the payout address.
    destination_address: str
    # The signed-in account making it; None when made signed out.
    account_id: int | None
    allow_contract_destination: bool = False
    note: str = ""
    order_id: str | None = None
    # The maker's payment window and accepted shortfall for every offered chain; None: each chain takes the account's
    # saved default for it, else the server's 30 minutes and 1%, resolved once when the
    # invoice is made (``offered_chains.py``).
    lifetime_seconds: int | None = None
    accuracy_percent: Decimal | None = None
    underpaid_open_until: datetime | None = None
    return_url: str | None = None
    # The payer's link after paying, over ``return_url`` (2026-10-21).
    success_url: str | None = None
    # The invoice's own receiver of its events (an account's only, checked by ``InvoiceCallbackURLCheck``).
    callback_url: str | None = None
    metadata: dict[str, JsonValue] | None = None
    # Set only by payments/payment_links, which counts its slots over these.
    payment_link_id: str | None = None
    # Set only by payments/invoice_schedules: the schedule and the start of the period this invoice bills; the pair is
    # unique (``ux_invoices_invoice_schedule_id_period_start``).
    invoice_schedule_id: str | None = None
    invoice_schedule_period_start: datetime | None = None
    # With ``order_id``: an expired, unpaid invoice of that order is replaced by this new one instead of returned
    # (Cryptomus ``is_refresh``, 2026-10-21).
    replace_expired: bool = False


class InvoicePaymentTerms(BaseModel):
    """One chain's payment window and accepted shortfall on one invoice, as resolved when it was made."""

    model_config = ConfigDict(frozen=True)

    lifetime_seconds: int
    accuracy_percent: Decimal


class InvoicePaymentTarget(BaseModel):
    """Where a new invoice is paid: an EVM deposit clone and its destination, or a Monero subaddress and its wallet's
    primary address with the wallet and minor it was derived from. An invoice offering several chains has only its
    destination until the payer picks (``deposit_address`` None)."""

    model_config = ConfigDict(frozen=True)

    deposit_address: str | None
    destination_address: str
    # The `latest` block when the deposit was predicted (EVM); None on Monero until the watcher reads the tip, and
    # while the deposit waits for the pick.
    latest_block_number: int | None
    monero_wallet_id: int | None = None
    subaddress_minor: int | None = None
    # The confirmations this Monero invoice counts final at (the receiver's setting or the chain default); None on
    # EVM.
    confirmations_final: int | None = None


class InvoiceCallbackURLChecker(Protocol):
    """Raises for a ``callback_url`` the account's webhooks could not send to, by the account webhook URL's rules (https, a
    public host) and with no account webhook, whose secret signs the callbacks."""

    async def check_invoice_callback_url(self, account_id: int, *, callback_url: str) -> None: ...


# Makes the checker on a session. Wired by app/lifespan from payments/account_webhooks, which sits above this domain
# (2026-10-21). A plain Callable, not a Protocol: ``InvoiceWiring`` is a pydantic model, which can check only that it is
# callable.
InvoiceCallbackURLCheck = Callable[[AsyncSession], InvoiceCallbackURLChecker]


class PaymentLinkInvoiceCounts(BaseModel):
    """One quantity link's invoices: those holding a slot, those of them that never free it again (paid, or closed
    with money on them) and those paid in full or over."""

    model_config = ConfigDict(frozen=True)

    slots_held: int
    slots_held_for_good: int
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
    """Money into a watched deposit found on chain: a token Transfer log, a native transaction, or (no transaction, no
    sender) a native rise no transaction explains. A payment when it is in the invoice's coin, else stray money, which is
    never counted (INC-001, 2026-10-11)."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    asset_symbol: str
    transaction_hash: str | None
    log_index: int
    transaction_index: int
    sender: str | None
    # False when there is no sender. One with contract code is never refunded automatically.
    sender_has_code: bool
    amount_base_units: int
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
    # None for the native coin, and for a coin no longer in chains.toml (``asset_is_listed`` tells them apart).
    token_address: str | None
    asset_is_listed: bool


class CanonicalTransactionPayments(BaseModel):
    """What one transaction pays one invoice in one asset on the canonical chain, read from its receipt once final;
    empty when the transaction is gone or reverted. It replaces every row of that transaction, invoice and asset."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    asset_symbol: str
    transaction_hash: str
    payments: list[AttributedPayment]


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
    """A mined, successful transaction as the chain shows it; ``final`` when its block is at or below the finalized head
    and still canonical."""

    model_config = ConfigDict(frozen=True)

    transaction_hash: str
    final: bool
    block_number: int
    block_hash: str
    block_timestamp: int
    transaction_index: int
    finalized_block_number: int
    transfers: list[TransactionTransfer]


class PaymentCheckResult(BaseModel):
    """What one "I paid" check found: the outcome and, where the payer's copy names them, the coin and its amount."""

    model_config = ConfigDict(frozen=True)

    outcome: PaymentCheckOutcome
    asset_symbol: str | None = None
    amount_base_units: int | None = None


class DepositRecoveryRequest(BaseModel):
    """A deposit to find again (``recover-deposit``): typed in, or read from one ``invoice_create`` log line."""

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
    status: InvoiceStatus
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


ADDRESS_PATTERN = r"^0x[0-9a-fA-F]{40}$"
DECIMAL_TEXT_PATTERN = r"^[0-9]+(\.[0-9]+)?$"
# Room for the whole asset list of chains.toml (10 on Polygon, 2026-10-11) and a few more.
MAXIMUM_INVOICE_ASSETS = 16
# Every enabled EVM chain, with room for more.
MAXIMUM_OFFERED_CHAINS = 8
# The asset symbol columns are 16 characters.
AssetSymbol = Annotated[str, Field(min_length=1, max_length=16)]
# The chain key columns are 32 characters.
ChainID = Annotated[str, Field(min_length=1, max_length=32)]
# The networks offered, in order, each with its exact coins (at least one) or null for the network's default coins.
AcceptedAssets = Annotated[
    dict[ChainID, Annotated[list[AssetSymbol], Field(min_length=1, max_length=MAXIMUM_INVOICE_ASSETS)] | None],
    Field(min_length=1, max_length=MAXIMUM_OFFERED_CHAINS),
]
ACCEPTED_ASSETS_DESCRIPTION = (
    "The networks the payer picks from, in order, each with its coins, or null for the network's default coins: the"
    " account's saved ones, or on a coin-priced invoice that coin. Left out or null, every enabled EVM network with its"
    " default coins. A coin-priced invoice takes exactly one network and that one coin."
)


class InvoicePriceRequest(APIRequest):
    """What an invoice asks: an amount in ``USD`` or ``EUR``, or in a coin by its symbol (in any case)."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: str = Field(min_length=3, max_length=16)


class CreateInvoiceRequest(APIRequest):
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
    return_url: WebPageURL | None = None
    # The payer page's link once paid (Cryptomus ``url_success``).
    success_url: WebPageURL | None = None
    # This invoice's events, signed with the account webhook's secret, beside the account webhook (Cryptomus
    # ``url_callback``). The account webhook URL's rules; 400 ``callback_url_needs_webhook`` with no account webhook.
    callback_url: str | None = Field(default=None, min_length=1, max_length=2048)
    metadata: InvoiceMetadata | None = None
    # With ``order_id``: an expired invoice of that order with no money on it is replaced by a new one (new id, new
    # deposit address, this request's terms) instead of being returned (Cryptomus ``is_refresh``).
    replace_expired: bool = False


class PublicInvoicePriceRequest(APIRequest):
    """What a public invoice asks, in USD only."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: Literal[FiatCurrency.USD]


class CreatePublicInvoiceRequest(APIRequest):
    """A USD invoice anyone can make, in the coins ticked on each network, or without ``accepted_assets`` in every coin
    of every enabled EVM network with a deposit factory. Signed out ``destination_address`` is required, and signed in
    it defaults to the account's payout address."""

    price: PublicInvoicePriceRequest
    accepted_assets: AcceptedAssets | None = Field(
        default=None,
        description="The networks the payer picks from, in order, each with its coins, or null for every coin of the"
        " network. Left out or null, every enabled EVM network with every coin.",
    )
    destination_address: str | None = Field(default=None, pattern=ADDRESS_PATTERN)
    note: MultilineText = Field(default="", max_length=500)


class ChoosePaymentOptionRequest(APIRequest):
    """The payer's pick: a coin on a network. ``chain_id`` may be left out only when the coin is offered on one
    network."""

    chain_id: str | None = Field(default=None, max_length=32)
    asset_symbol: AssetSymbol


class RefundRequestRequest(APIRequest):
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    signature: str = Field(pattern=r"^0x[0-9a-fA-F]{130}$")


class AccountRefundRequest(APIRequest):
    # The payer to refund: an address that sent money to the invoice.
    to_address: str = Field(pattern=ADDRESS_PATTERN)
    # In the invoice's coin.
    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)


class InvoicePrice(APIResponse):
    """What was asked: an amount in ``USD`` or ``EUR``, or in a coin by its symbol. ``amount`` is null only for a coin the
    gateway no longer lists."""

    amount: str | None
    currency: str


class EstimatedValue(APIResponse):
    """What is asked is worth this in USD and EUR; the one it is priced in is exact, any other null while no feed
    answers."""

    usd: str | None
    eur: str | None


class PaymentOption(APIResponse):
    """One coin on one chain an invoice or link offers, with what it would ask now (not a quote); ``amount`` is null
    when that chain's feeds do not answer, which leaves the chain's other options and every other chain's alone. Never
    an address."""

    chain: InvoiceChain
    asset: ChainAsset
    amount: str | None


class InvoiceQuote(APIResponse):
    asset_price_usd: str
    expires_at: datetime


class InvoicePublicPayment(APIResponse):
    transaction_hash: str | None
    # Null on Monero, which hides the sender.
    from_address: str | None
    amount: str
    block_number: int
    is_final: bool


class InvoiceSweep(APIResponse):
    """A final sweep is one asset's DepositSwept event; a sweep under way or failed moves whatever the deposit holds,
    so its ``asset_symbol`` and ``amount`` are null."""

    transaction_hash: str | None
    asset_symbol: str | None
    amount: str | None
    status: InvoiceSweepStatus


class InvoiceRefund(APIResponse):
    transaction_hash: str | None
    to_address: str | None
    # The invoice's asset, or a stray payment's when one was sent back.
    asset_symbol: str | None
    amount: str
    status: OperationStatus


class InvoicePublicStrayPayment(APIResponse):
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


class RefundOfferSender(APIResponse):
    from_address: str
    amount: str


class InvoiceRefundOffer(APIResponse):
    is_available: bool
    # Null when a refund is available.
    unavailable_reason: RefundUnavailableReason | None
    senders: list[RefundOfferSender]


class InvoiceSellerSupportContact(APIResponse):
    """How the payer reaches the seller: never the username."""

    # Members named one by one, so the API document lists the values on this field.
    kind: Literal[SupportContactKind.EMAIL, SupportContactKind.TELEGRAM, SupportContactKind.URL]
    display_text: str
    # `mailto:...`, `https://t.me/name` or an https link.
    href: str


class InvoicePublicResponse(APIResponse):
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
    # Money for it is on its way and not counted yet: in Monero's pool, or in a block that is not final. Nobody should
    # pay or refund meanwhile. False once it is closed.
    is_payment_seen: bool
    # A Monero invoice's confirmations of its best payment (its newest credited one, 0 while nothing is credited) and
    # the count at which money moves; both null on every EVM invoice, and until the payer picks.
    confirmations: int | None
    required_confirmations: int | None
    # The invoice's account's support contact; null for a signed-out invoice or an account that set none.
    seller_support_contact: InvoiceSellerSupportContact | None
    created_at: datetime
    updated_at: datetime
    # From then on no money counts for it; null while it is open. A paid one closes once its money is sent on.
    closed_at: datetime | None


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


class InvoicePageResponse(APIResponse):
    items: list[InvoiceAccountResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None


class RefundOfferItemResponse(APIResponse):
    # The payer the refund goes back to, whose wallet signs ``message``.
    to_address: str
    amount: str
    asset_symbol: str
    nonce: str
    message: str
    expires_at: datetime


class RefundOfferListResponse(APIResponse):
    """Every offer at once: ``next_cursor`` is always null."""

    items: list[RefundOfferItemResponse]
    next_cursor: str | None


class PaymentCheckRequest(APIRequest):
    """The payer's "I paid": without ``transaction_hash`` the deposit is reread; with it, that
    transaction is looked up. Any text up to 200 characters: one that is not an EVM hash is the outcome
    ``hash_malformed``, not a refusal, so the page can say what it looks like instead."""

    transaction_hash: str | None = Field(default=None, max_length=200)


class PaymentCheckResponse(APIResponse):
    """What the check found; the coin and amount the copy names (null where it names none); the invoice as it now
    stands."""

    outcome: PaymentCheckOutcome
    asset_symbol: str | None
    amount: str | None
    invoice: InvoicePublicResponse


class MoneroChainSummary(APIResponse):
    """An enabled Monero chain an account can set a wallet on."""

    id: str
    name: str
    network: MoneroNetwork


class MoneroWallet(APIResponse):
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


class MoneroWalletSettingsResponse(APIResponse):
    """``GET`` and ``PUT /account/monero-wallet`` and ``POST /account/monero-wallet/lookahead-confirmations``."""

    monero_chains: list[MoneroChainSummary]
    wallet: MoneroWallet | None


class MoneroWalletChangeOptionsRequest(APIRequest):
    """``POST /account/monero-wallet/change-options``: the wallet the passkey check approves; the ``PUT`` that carries
    the assertion must name the same one."""

    chain_id: str = Field(min_length=1, max_length=32)
    primary_address: str = Field(min_length=1, max_length=106)


class SetMoneroWalletRequest(APIRequest):
    """``PUT /account/monero-wallet``: the wallet and ``credential.toJSON()`` of the passkey check from ``POST
    /account/monero-wallet/change-options``."""

    chain_id: str = Field(min_length=1, max_length=32)
    # A standard primary address is 95 base58 characters. Only bounded here: the sidecar judges length, checksum and
    # network, so every wrong address is one refusal, `monero_address_invalid`.
    primary_address: str = Field(min_length=1, max_length=106)
    private_view_key: MoneroPrivateViewKey
    credential: dict[str, JsonValue]


class ConfirmMoneroLookaheadRequest(APIRequest):
    """``POST /account/monero-wallet/lookahead-confirmations``: the receiver ran ``set subaddress-lookahead 50:1000``
    in this chain's wallet."""

    chain_id: str = Field(min_length=1, max_length=32)


# What the Invoice resource is built from


class InvoiceSnapshot(BaseModel):
    """Everything the resource is built from, read in one go."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    invoice: Invoice
    # None while the operator has the invoice's chain switched off: its coins and their decimals are unknown then.
    chain: ChainConfiguration | None
    # The picked coin as the chain configures it; None until a coin is picked.
    asset: AssetConfiguration | None
    payments: list[InvoicePayment]
    # Money in assets the invoice did not ask for (INC-001); never counted.
    stray_payments: list[InvoiceStrayPayment]
    sweep_events: list[DepositSweepEvent]
    operations: list[OperationValue]
    latest_quote: QuoteValue | None
    # None when no feed answered.
    prices: ChainPrices | None
    # While the invoice awaits its pick: every offered chain still switched on and, of those, the ones whose feeds
    # answered; empty otherwise.
    offered_chains: dict[str, ChainConfiguration]
    option_prices_by_chain: dict[str, ChainPrices]
    minimum_refund_usd: Decimal
    public_base_url: str
    # True only on the operator accounts' own invoices paying the operator's own address
    # (``RefundRules.pays_the_operator``): the float refunds only money that went to the operator.
    float_refunds_allowed: bool
    # The invoice's account's support contact; None signed out or unset.
    seller_support_contact: SellerSupportContact | None
    # A Monero invoice's outputs as the scanner sidecar wrote them; empty on every EVM invoice.
    monero_payments: list[MoneroPayment]
