"""Quantity link request bodies and resources. Amounts are decimal strings.

Typed log records of the payment_links domain. Ids and counts only; never a note or a client IP.
"""

from datetime import datetime

from pydantic import Field

from app.payments.chains.invoice_payment_terms import AccuracyPercent, InvoiceLifetimeSeconds
from app.payments.invoices.models import (
    ADDRESS_PATTERN,
    DECIMAL_TEXT_PATTERN,
    AcceptedAssets,
    AssetSymbol,
    EstimatedValue,
    InvoicePrice,
    PaymentOption,
)
from app.payments.payment_links.enums import PaymentLinkStatus
from app.shared.logging import LogEvent
from app.shared.models import ApiRequest, ApiResponse, MultilineText, WebPageUrl

MAXIMUM_PAYMENT_LINK_QUANTITY = 1000


class PaymentLinkPriceRequest(ApiRequest):
    """What each payer's invoice asks, in ``USD`` or ``EUR`` (in any case): a coin-priced link is not offered."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: str = Field(pattern=r"^([Uu][Ss][Dd]|[Ee][Uu][Rr])$")


class CreatePaymentLinkRequest(ApiRequest):
    price: PaymentLinkPriceRequest
    accepted_assets: AcceptedAssets | None = Field(
        default=None,
        description="The networks the payer picks from, in order, each with its coins, or null for the account's saved"
        " coins there. Left out or null, every enabled EVM network with the account's saved coins.",
    )
    destination_address: str | None = Field(default=None, pattern=ADDRESS_PATTERN)
    allow_contract_destination: bool = False
    note: MultilineText = Field(default="", max_length=500)
    quantity: int = Field(ge=1, le=MAXIMUM_PAYMENT_LINK_QUANTITY)
    # Each payer's invoice's payment window and accepted shortfall. Left out (or null), each payer's invoice takes the
    # account's saved default for the chain the payer picks, as it stands when that payer taps, else the server's.
    lifetime_seconds: InvoiceLifetimeSeconds | None = None
    underpayment_tolerance_percent: AccuracyPercent | None = None
    return_url: WebPageUrl | None = None


class CreatePaymentLinkInvoiceRequest(ApiRequest):
    """The payer's pick: a coin on a network. ``chain_id`` may be left out only when the coin is offered on one
    network."""

    chain_id: str | None = Field(default=None, max_length=32)
    asset_symbol: AssetSymbol


class PaymentLinkPublicResponse(ApiResponse):
    id: str
    url: str
    status: PaymentLinkStatus
    quantity: int
    slots_left: int
    # Every coin on every offered network with its estimate; a network whose feeds do not answer has no amounts, the
    # rest do.
    payment_options: list[PaymentOption]
    price: InvoicePrice
    estimated_value: EstimatedValue
    note: str
    created_at: datetime


class PaymentLinkAccountResponse(PaymentLinkPublicResponse):
    destination_address: str
    # As the link was made: null means each payer's invoice takes the account's default for its chain, else the
    # server's (each invoice's own `expires_at` and `underpayment_tolerance_percent` say what it got).
    lifetime_seconds: int | None
    underpayment_tolerance_percent: str | None
    return_url: str | None
    # Invoices paid, underpaid, confirming or still open; paid ones are `paid_count`.
    slots_held: int
    paid_count: int
    closed_at: datetime | None


class PaymentLinkPageResponse(ApiResponse):
    items: list[PaymentLinkAccountResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None


class PaymentLinkCreated(LogEvent):
    message = "Quantity link created"
    operation = "payment_link_create"
    payment_link_id: str
    chain_key: str
    quantity: int


class PaymentLinkInvoiceCreated(LogEvent):
    message = "A payer took a slot of a quantity link"
    operation = "payment_link_invoice"
    payment_link_id: str
    invoice_id: str
    slots_held: int
    quantity: int


class PaymentLinkSoldOutRefused(LogEvent):
    message = "A payer was refused: every slot of the quantity link is paid or held"
    operation = "payment_link_invoice"
    payment_link_id: str
    quantity: int


class PaymentLinkClosed(LogEvent):
    message = "Quantity link closed by its account"
    operation = "payment_link_close"
    payment_link_id: str
