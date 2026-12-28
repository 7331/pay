"""Quantity link request bodies and resources. Amounts are decimal strings."""

from datetime import datetime

from pydantic import Field

from app.payments.invoices.models import (
    DECIMAL_TEXT_PATTERN,
    AcceptedAssets,
    EstimatedValue,
    InvoicePrice,
    InvoiceTermsRequest,
    PaymentOption,
)
from app.payments.payment_links.enums import PaymentLinkStatus
from app.shared.models import APIRequest, APIResponse

MAXIMUM_PAYMENT_LINK_QUANTITY = 1000


class PaymentLinkPriceRequest(APIRequest):
    """What each payer's invoice asks, in ``USD`` or ``EUR`` (in any case): a coin-priced link is not offered."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: str = Field(pattern=r"^([Uu][Ss][Dd]|[Ee][Uu][Rr])$")


class CreatePaymentLinkRequest(InvoiceTermsRequest):
    price: PaymentLinkPriceRequest
    accepted_assets: AcceptedAssets | None = Field(
        default=None,
        description="The networks the payer picks from, in order, each with its coins, or null for the account's saved"
        " coins there. Left out or null, every enabled EVM network with the account's saved coins.",
    )
    quantity: int = Field(ge=1, le=MAXIMUM_PAYMENT_LINK_QUANTITY)


class PaymentLinkPublicResponse(APIResponse):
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


class PaymentLinkPageResponse(APIResponse):
    items: list[PaymentLinkAccountResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None
