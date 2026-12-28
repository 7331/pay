"""What the API answers, field for field (https://pay.7331.org/docs).

Amounts travel as decimal strings and become ``Decimal`` here, never a float. Times are timezone-aware. Fields this
release does not know are ignored.

An event holds its invoice or deposit address as it stood when the event was recorded, so a field added to
``Invoice``, ``DepositAddress`` or ``DepositAddressPayment`` later needs a default: older events lack it.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Generic, TypeAlias, TypedDict, TypeVar

from pydantic import AliasPath, BaseModel, ConfigDict, Field, JsonValue

from pay_7331.enums import (
    ChainKind,
    EventType,
    InvoiceStatus,
    PaymentLinkStatus,
    RefundStatus,
    RefundUnavailableReason,
    ScheduleInterval,
    ScheduleStatus,
    StrayRefundHandling,
    SupportContactKind,
    SweepStatus,
    UncreditedReason,
)

# A str, Decimal or int. A float is refused: it could not be exact.
Amount: TypeAlias = str | Decimal | int
# The networks a payer picks from, in order, each with its coins, or None for the network's default coins.
AcceptedAssets: TypeAlias = Mapping[str, Sequence[str] | None]


class PriceInput(TypedDict):
    """What to ask for: ``{"amount": "5", "currency": "USD"}``. ``currency`` is USD, EUR or a coin's symbol."""

    amount: Amount
    currency: str


class PayModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


ItemType = TypeVar("ItemType", bound=PayModel)


class Page(PayModel, Generic[ItemType]):
    """One page of a list. Pass ``next_cursor`` back as ``cursor`` for the page after it; None on the last page."""

    items: list[ItemType]
    next_cursor: str | None


class Asset(PayModel):
    symbol: str
    name: str
    decimals: int
    # None for the network's native coin.
    token_address: str | None


class Chain(PayModel):
    """A network. ``id`` is its name in this API, such as ``polygon``: what every ``chain_id`` takes and answers."""

    id: str
    name: str
    kind: Annotated[ChainKind | str, Field(union_mode="left_to_right")]
    # The EIP-155 number a wallet switches to; None on Monero.
    evm_chain_id: int | None
    explorer_url: str
    # How long a payment usually takes to count.
    expected_finality_seconds: int
    # Monero only: an EVM network waits for its own finality instead.
    required_confirmations: int | None


class ListedChain(Chain):
    """A network a new invoice can use, its coins, and what an invoice on it takes when neither the request nor the
    account says otherwise."""

    assets: list[Asset]
    default_accepted_assets: list[str]
    default_invoice_lifetime_seconds: int
    default_underpayment_tolerance_percent: Decimal


class Rate(PayModel):
    """What one whole coin is worth. A guide, not a quote; both None while the network's price feeds do not answer."""

    chain_id: str
    asset_symbol: str
    usd: Decimal | None
    eur: Decimal | None


class Price(PayModel):
    """What was asked. ``amount`` is None in one rare case: a price in a coin the gateway no longer lists."""

    amount: Decimal | None
    # USD, EUR or a coin's symbol.
    currency: str


class EstimatedValue(PayModel):
    """What the price is worth in USD and EUR; either is None while no price feed answers."""

    usd: Decimal | None
    eur: Decimal | None


class PaymentOption(PayModel):
    """One coin on one network the payer can still pick. ``amount`` is an estimate, None while the network's price
    feeds do not answer."""

    chain: Chain
    asset: Asset
    amount: Decimal | None


class Quote(PayModel):
    asset_price_usd: Decimal
    expires_at: datetime


class Payment(PayModel):
    # Both None when no transaction explains the money; the sender is always None on Monero, which hides it.
    transaction_hash: str | None
    from_address: str | None
    amount: Decimal
    block_number: int
    is_final: bool


class StrayPayment(PayModel):
    """Money in a coin the invoice did not ask for. It never counts as payment."""

    asset_symbol: str
    amount: Decimal
    from_address: str | None
    transaction_hash: str | None
    block_number: int
    is_final: bool
    is_swept: bool
    refund_handling: Annotated[StrayRefundHandling | str, Field(union_mode="left_to_right")]


class Sweep(PayModel):
    """A transfer from the deposit address to the receiver. The coin and the amount are None until it is final."""

    transaction_hash: str | None
    asset_symbol: str | None
    amount: Decimal | None
    status: Annotated[SweepStatus | str, Field(union_mode="left_to_right")]


class Refund(PayModel):
    transaction_hash: str | None
    to_address: str | None
    asset_symbol: str | None
    amount: Decimal
    status: Annotated[RefundStatus | str, Field(union_mode="left_to_right")]


class RefundableSender(PayModel):
    from_address: str
    amount: Decimal


class RefundOffer(PayModel):
    """Whether the gateway would send money back to the payer, and why not."""

    is_available: bool
    unavailable_reason: Annotated[RefundUnavailableReason | str | None, Field(union_mode="left_to_right")]
    senders: list[RefundableSender]


class SupportContact(PayModel):
    kind: Annotated[SupportContactKind | str, Field(union_mode="left_to_right")]
    display_text: str
    href: str


class Invoice(PayModel):
    """Fulfil an order when ``is_paid``. ``url`` is the page to send the customer to."""

    id: str
    url: str
    status: Annotated[InvoiceStatus | str, Field(union_mode="left_to_right")]
    order_id: str | None
    # Your own keys and values; the payer never sees them.
    metadata: dict[str, JsonValue] | None
    price: Price
    estimated_value: EstimatedValue
    # What the payer picked; both None until then.
    chain: Chain | None
    asset: Asset | None
    # What there is to pick from while the status is ``awaiting_asset``; empty after.
    payment_options: list[PaymentOption]
    deposit_address: str | None
    # In the picked coin; all None until the pick.
    amount_due: Decimal | None
    amount_received: Decimal | None
    amount_remaining: Decimal | None
    quote: Quote | None
    # A wallet link holding the address and the amount.
    payment_uri: str | None
    # You took an underpaid amount as paid in full.
    is_partial_payment_accepted: bool
    # Money arrived after the invoice was closed.
    has_late_payment: bool
    # Monero only: a payment is on its way and not in a block yet.
    is_payment_seen: bool
    # A transfer to the receiver failed and the gateway's operator looks into it.
    is_sweep_blocked: bool
    # Monero only, and None until the pick: those of its newest payment, 0 before one is in a block.
    confirmations: int | None
    required_confirmations: int | None
    payments: list[Payment]
    stray_payments: list[StrayPayment]
    sweeps: list[Sweep]
    refunds: list[Refund]
    refund_offer: RefundOffer
    destination_address: str
    # In percent. Provisional, like ``expires_at``, while the payer still picks among several networks.
    underpayment_tolerance_percent: Decimal
    note: str
    return_url: str | None
    success_url: str | None
    callback_url: str | None
    # The payment link or the schedule that made it, and the start of the period the schedule bills.
    payment_link_id: str | None
    schedule_id: str | None
    schedule_period_start: datetime | None
    # The expired invoice of the same order this one replaced, and the one that replaced this.
    replaces_invoice_id: str | None
    replaced_by_invoice_id: str | None
    seller_support_contact: SupportContact | None
    # When the payment window closes.
    expires_at: datetime | None
    # When an underpaid invoice stops taking top-ups; None when it has no such time.
    underpaid_open_until: datetime | None
    # When it became paid, overpaid or accepted as partially paid.
    paid_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @property
    def is_paid(self) -> bool:
        """The money is final and the order can be fulfilled: ``paid`` or ``overpaid``, a partial payment you
        accepted included."""
        return self.status in {InvoiceStatus.PAID, InvoiceStatus.OVERPAID}

    @property
    def is_payable(self) -> bool:
        """The customer can still pay at ``url``: nothing was paid and the payment window is open, or it is underpaid
        and still takes top-ups. False while a payment is already on its way, so that nobody is asked to pay twice."""
        # A Monero payment not in a block yet and a top-up of an underpaid invoice leave the status as it was.
        if self.is_payment_seen or any(not payment.is_final for payment in self.payments):
            return False
        now = datetime.now(timezone.utc)
        match self.status:
            case InvoiceStatus.AWAITING_ASSET | InvoiceStatus.AWAITING_PAYMENT:
                return self.expires_at is None or now < self.expires_at
            case InvoiceStatus.UNDERPAID:
                # Any refund in the invoice's own coin closes it, though its status stays ``underpaid``.
                own_symbol = self.asset.symbol if self.asset is not None else None
                is_refunded = any(refund.asset_symbol == own_symbol for refund in self.refunds)
                return not is_refunded and (self.underpaid_open_until is None or now < self.underpaid_open_until)
            case _:
                return False

    @property
    def is_cancellable(self) -> bool:
        """``pay.invoices.cancel`` would take it: ``awaiting_asset`` or ``awaiting_payment`` with no money received or
        on its way."""
        return (
            self.status in {InvoiceStatus.AWAITING_ASSET, InvoiceStatus.AWAITING_PAYMENT}
            and not self.amount_received
            and not self.is_payment_seen
        )


class PaymentLink(PayModel):
    """One link that up to ``quantity`` customers pay, each through an invoice of their own."""

    id: str
    url: str
    status: Annotated[PaymentLinkStatus | str, Field(union_mode="left_to_right")]
    quantity: int
    # Free now; paid; and held, by paid invoices and open ones together.
    slots_left: int
    paid_count: int
    slots_held: int
    price: Price
    estimated_value: EstimatedValue
    payment_options: list[PaymentOption]
    destination_address: str
    # None when each invoice takes the account's setting for the network its payer picks.
    lifetime_seconds: int | None
    underpayment_tolerance_percent: Decimal | None
    note: str
    return_url: str | None
    created_at: datetime
    closed_at: datetime | None


class DepositAddressPayment(PayModel):
    """Credit your customer with ``value_usd`` once per ``id``, and only when ``is_credited``."""

    id: str
    asset_symbol: str
    amount: Decimal
    # What it was worth when it was credited; None only for money that was not credited.
    value_usd: Decimal | None
    asset_price_usd: Decimal | None
    is_credited: bool
    uncredited_reason: Annotated[UncreditedReason | str | None, Field(union_mode="left_to_right")]
    # Both None when no transaction explains the money: a contract sent it.
    transaction_hash: str | None
    from_address: str | None
    block_number: int
    created_at: datetime


class DepositAddressSweep(PayModel):
    transaction_hash: str | None
    status: Annotated[SweepStatus | str, Field(union_mode="left_to_right")]


class DepositAddress(PayModel):
    """A customer's permanent address: they pay to ``address`` as often as they like."""

    id: str
    customer_reference: str
    chain: Chain
    # The coins it credits.
    asset_symbols: list[str]
    address: str
    destination_address: str
    is_sweep_blocked: bool
    # The credited payments only.
    total_received_usd: Decimal
    payment_count: int
    last_payment_at: datetime | None
    created_at: datetime
    # The newest 100, and only from ``pay.deposit_addresses.get``; empty everywhere else.
    payments: list[DepositAddressPayment]


class Schedule(PayModel):
    """Makes an invoice every ``interval``. You send each one's ``url`` to the customer: the gateway sends nothing."""

    id: str
    status: Annotated[ScheduleStatus | str, Field(union_mode="left_to_right")]
    interval: Annotated[ScheduleInterval | str, Field(union_mode="left_to_right")]
    starts_at: datetime
    ends_after_invoice_count: int | None
    ends_at: datetime | None
    # None while paused and once it has ended.
    next_period_start: datetime | None
    created_invoice_count: int
    last_invoice_created_at: datetime | None
    # Why the last attempt made no invoice, an API error code; None after a success.
    last_failure_code: str | None
    last_failure_at: datetime | None
    price: Price
    accepted_assets: dict[str, list[str]]
    destination_address: str
    note: str
    metadata: dict[str, JsonValue] | None
    # Each invoice's ``order_id`` is this, a dash and the period's first day as YYYYMMDD.
    order_id_prefix: str
    # None: 12 hours.
    lifetime_seconds: int | None
    # None: the account's setting for the invoice's network.
    underpayment_tolerance_percent: Decimal | None
    return_url: str | None
    success_url: str | None
    callback_url: str | None
    paused_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime


class Event(PayModel):
    """Something that happened to an invoice or a deposit address, as it stood then. ``invoice`` is set on
    ``invoice.*``, ``refund.*`` and ``schedule.*`` events; ``deposit_address`` on ``deposit_address.*`` ones, with the
    ``payment`` or the ``sweep`` the event is about."""

    # The same id a webhook delivers the event under.
    id: str
    type: Annotated[EventType | str, Field(union_mode="left_to_right")]
    created_at: datetime
    # None on an event about a deposit address.
    invoice_id: str | None
    invoice: Invoice | None = Field(default=None, validation_alias=AliasPath("data", "invoice"))
    deposit_address: DepositAddress | None = Field(default=None, validation_alias=AliasPath("data", "deposit_address"))
    payment: DepositAddressPayment | None = Field(default=None, validation_alias=AliasPath("data", "payment"))
    sweep: DepositAddressSweep | None = Field(default=None, validation_alias=AliasPath("data", "sweep"))
    # The same as sent, for what this release has no field for.
    data: JsonValue = Field(repr=False)


class WebhookEvent(PayModel):
    """A verified webhook delivery. Never fulfil one with ``is_test``: "Send test event" in Settings sent it and its
    invoice does not exist.

    ``id`` is the same on every retry, so store it and skip one you have seen. ``invoice``, ``deposit_address``,
    ``payment`` and ``sweep`` are set as on ``Event``."""

    is_test: bool
    id: str
    type: Annotated[EventType | str, Field(union_mode="left_to_right")]
    timestamp: datetime
    invoice: Invoice | None = Field(default=None, validation_alias=AliasPath("data", "invoice"))
    deposit_address: DepositAddress | None = Field(default=None, validation_alias=AliasPath("data", "deposit_address"))
    payment: DepositAddressPayment | None = Field(default=None, validation_alias=AliasPath("data", "payment"))
    sweep: DepositAddressSweep | None = Field(default=None, validation_alias=AliasPath("data", "sweep"))
    # The same as sent, for what this release has no field for.
    data: JsonValue = Field(repr=False)
