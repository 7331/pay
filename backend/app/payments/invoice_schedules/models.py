"""Invoice schedule request bodies and resources. Amounts are decimal strings.

Typed log records of the invoice_schedules domain. Ids, codes and counts only; never a note, an address or a URL.
"""

from datetime import datetime
import logging

from pydantic import Field, JsonValue

from app.payments.chains.invoice_payment_terms import (
    MAXIMUM_INVOICE_LIFETIME_SECONDS,
    AccuracyPercent,
    InvoiceLifetimeSeconds,
)
from app.payments.invoice_schedules.enums import InvoiceScheduleInterval, InvoiceScheduleStatus
from app.payments.invoices.models import (
    ADDRESS_PATTERN,
    DECIMAL_TEXT_PATTERN,
    MAXIMUM_INVOICE_ASSETS,
    MAXIMUM_OFFERED_CHAINS,
    AssetsByChain,
    AssetSymbol,
    ChainKey,
    InvoiceAccountResponse,
    InvoiceMetadata,
    RequestTime,
)
from app.shared.logging import LogEvent
from app.shared.models import ApiRequest, ApiResponse, IdentifierText, MultilineText, WebPageUrl

# The payer gets the link from the account's server, not at checkout, so where the schedule sets no window a scheduled
# invoice waits the longest an invoice may (12 hours), whatever the account's per-network window says;
# `refresh_expired` on `POST /invoices` makes a new one after.
DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS = MAXIMUM_INVOICE_LIFETIME_SECONDS
# An order id is at most 128 characters: the prefix, a dash and eight digits of the day fit.
MAXIMUM_ORDER_ID_PREFIX_LENGTH = 100
MAXIMUM_ENDS_AFTER_INVOICE_COUNT = 10_000


class CreateInvoiceScheduleRequest(ApiRequest):
    """``POST /invoices``' fields for every invoice (no ``order_id``, ``refresh_expired`` or
    ``underpaid_open_until``: each invoice gets its own order id, and an absolute time would not repeat), plus when."""

    amount: str = Field(pattern=DECIMAL_TEXT_PATTERN, max_length=40)
    currency: str = Field(min_length=3, max_length=16)
    chain: str | None = Field(default=None, max_length=32)
    chains: list[ChainKey] | None = Field(default=None, min_length=1, max_length=MAXIMUM_OFFERED_CHAINS)
    assets: list[AssetSymbol] | None = Field(default=None, min_length=1, max_length=MAXIMUM_INVOICE_ASSETS)
    assets_by_chain: AssetsByChain | None = None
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
    accuracy_percent: AccuracyPercent | None = None
    return_url: WebPageUrl | None = None
    success_url: WebPageUrl | None = None
    callback_url: str | None = Field(default=None, min_length=1, max_length=2048)
    interval: InvoiceScheduleInterval
    # The first period's start (a time without a zone is UTC); now when left out, so the first invoice comes at once.
    starts_at: RequestTime | None = None
    # At most one end: after this many invoices, or no period starting at or after this time. Neither: until cancelled.
    ends_after_invoice_count: int | None = Field(default=None, ge=1, le=MAXIMUM_ENDS_AFTER_INVOICE_COUNT)
    ends_at: RequestTime | None = None


class InvoiceScheduleResponse(ApiResponse):
    id: str
    status: InvoiceScheduleStatus
    interval: InvoiceScheduleInterval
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
    amount: str
    currency: str
    # The chains and coins every invoice offers, as resolved when the schedule was made.
    chains: list[str]
    assets: list[str]
    assets_by_chain: dict[str, list[str]] | None
    destination_address: str
    note: str
    metadata: dict[str, JsonValue] | None
    order_id_prefix: str
    # As the schedule was made. Null window: 12 hours. Null shortfall: the account's default for the invoice's network,
    # else 1% (each invoice's own `expires_at` and `accuracy_percent` say what it got).
    lifetime_seconds: int | None
    accuracy_percent: str | None
    return_url: str | None
    success_url: str | None
    callback_url: str | None
    paused_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime


class InvoiceScheduleListResponse(ApiResponse):
    invoice_schedules: list[InvoiceScheduleResponse]


class InvoiceScheduleInvoiceListResponse(ApiResponse):
    # Newest period first, at most 200; `GET /invoices?order_id_prefix=` pages through all of them.
    invoices: list[InvoiceAccountResponse]


class InvoiceScheduleCreated(LogEvent):
    message = "Invoice schedule created"
    operation = "invoice_schedule_create"
    invoice_schedule_id: str
    interval: str


class InvoiceScheduleStatusChanged(LogEvent):
    message = "Invoice schedule status changed by its account"
    operation = "invoice_schedule_status"
    invoice_schedule_id: str
    previous_status: str
    status: str


class ScheduledInvoiceCreated(LogEvent):
    message = "A schedule's period came due and its invoice was made"
    operation = "scheduled_invoice_create"
    invoice_schedule_id: str
    invoice_id: str
    period_index: int
    # Periods that came due while nothing could bill them (the watcher was down, or attempts failed past the next
    # period's start): never billed afterwards.
    skipped_period_count: int


class ScheduledInvoiceFailed(LogEvent):
    level = logging.WARNING
    message = "A schedule's due invoice could not be made; retried later"
    operation = "scheduled_invoice_create"
    invoice_schedule_id: str
    period_index: int
    failure_code: str
    consecutive_failure_count: int
    retry_in_seconds: int


class ScheduledInvoiceFailedUnexpectedly(LogEvent):
    level = logging.ERROR
    message = "A schedule's due invoice failed with an unexpected error; retried later"
    operation = "scheduled_invoice_create"
    invoice_schedule_id: str


class ScheduledInvoicePeriodAlreadyBilled(LogEvent):
    level = logging.WARNING
    message = "A schedule's due invoice hit the one-invoice-per-period index; another runner billed it, retried later"
    operation = "scheduled_invoice_create"
    invoice_schedule_id: str


class InvoiceScheduleCompleted(LogEvent):
    message = "Invoice schedule reached its end"
    operation = "scheduled_invoice_create"
    invoice_schedule_id: str
    created_invoice_count: int
