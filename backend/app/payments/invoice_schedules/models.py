"""Schedule request bodies and resources. Amounts are decimal strings."""

from datetime import datetime

from pydantic import Field, JsonValue

from app.payments.chains.invoice_payment_terms import (
    MAXIMUM_INVOICE_LIFETIME_SECONDS,
    AccuracyPercent,
    InvoiceLifetimeSeconds,
)
from app.payments.invoice_schedules.enums import ScheduleInterval, ScheduleStatus
from app.payments.invoices.models import (
    ACCEPTED_ASSETS_DESCRIPTION,
    ADDRESS_PATTERN,
    AcceptedAssets,
    InvoicePrice,
    InvoicePriceRequest,
)
from app.payments.invoices.request_value_bounds import InvoiceMetadata, RequestTime
from app.shared.models import APIRequest, APIResponse, IdentifierText, MultilineText, WebPageURL

# The payer gets the link from the account's server, not at checkout, so where the schedule sets no window a scheduled
# invoice waits the longest an invoice may (12 hours), whatever the account's per-network window says;
# `replace_expired` on `POST /invoices` makes a new one after.
DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS = MAXIMUM_INVOICE_LIFETIME_SECONDS
# An order id is at most 128 characters: the prefix, a dash and eight digits of the day fit.
MAXIMUM_ORDER_ID_PREFIX_LENGTH = 100
MAXIMUM_ENDS_AFTER_INVOICE_COUNT = 10_000


class CreateScheduleRequest(APIRequest):
    """``POST /invoices``' fields for every invoice (no ``order_id``, ``replace_expired`` or
    ``underpaid_open_until``: each invoice gets its own order id, and an absolute time would not repeat), plus when."""

    price: InvoicePriceRequest
    # Resolved once, when the schedule is made: EVM networks only.
    accepted_assets: AcceptedAssets | None = Field(default=None, description=ACCEPTED_ASSETS_DESCRIPTION)
    destination_address: str | None = Field(default=None, pattern=ADDRESS_PATTERN)
    allow_contract_destination: bool = False
    note: MultilineText = Field(default="", max_length=500)
    metadata: InvoiceMetadata | None = None
    # Each invoice's ``order_id`` is ``<order_id_prefix>-<YYYYMMDD>`` of its period's start (UTC); the schedule's id
    # when left out.
    order_id_prefix: IdentifierText | None = Field(
        default=None, min_length=1, max_length=MAXIMUM_ORDER_ID_PREFIX_LENGTH
    )
    # Every invoice's payment window and accepted shortfall. Window left out (or null): 12 hours, never the account's
    # per-network window. Shortfall left out: the account's saved default for the invoice's network as it stands when
    # the invoice is made, else 1%.
    lifetime_seconds: InvoiceLifetimeSeconds | None = None
    underpayment_tolerance_percent: AccuracyPercent | None = None
    return_url: WebPageURL | None = None
    success_url: WebPageURL | None = None
    callback_url: str | None = Field(default=None, min_length=1, max_length=2048)
    interval: ScheduleInterval
    # The first period's start (a time without a zone is UTC); now when left out, so the first invoice comes at once.
    starts_at: RequestTime | None = None
    # At most one end: after this many invoices, or no period starting at or after this time. Neither: until cancelled.
    ends_after_invoice_count: int | None = Field(default=None, ge=1, le=MAXIMUM_ENDS_AFTER_INVOICE_COUNT)
    ends_at: RequestTime | None = None


class ScheduleResponse(APIResponse):
    id: str
    status: ScheduleStatus
    interval: ScheduleInterval
    starts_at: datetime
    ends_after_invoice_count: int | None
    ends_at: datetime | None
    # The start of the next period to bill; null once ended (and while paused, until it is resumed).
    next_period_start: datetime | None
    created_invoice_count: int
    last_invoice_created_at: datetime | None
    # Why the last attempt made no invoice (an API error code, e.g. `price_unavailable`); null after a success.
    last_failure_code: str | None
    last_failure_at: datetime | None
    price: InvoicePrice
    # The networks and coins every invoice offers, in order, as resolved when the schedule was made.
    accepted_assets: dict[str, list[str]]
    destination_address: str
    note: str
    metadata: dict[str, JsonValue] | None
    order_id_prefix: str
    # As the schedule was made. Null window: 12 hours. Null shortfall: the account's default for the invoice's network,
    # else 1% (each invoice's own `expires_at` and `underpayment_tolerance_percent` say what it got).
    lifetime_seconds: int | None
    underpayment_tolerance_percent: str | None
    return_url: str | None
    success_url: str | None
    callback_url: str | None
    paused_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SchedulePageResponse(APIResponse):
    items: list[ScheduleResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None
