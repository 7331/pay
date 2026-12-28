"""Wire body of an account event.

Read types of account events.

Typed log records of the account event stream. Ids only: never an event's data.
"""

from datetime import datetime
import logging

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.payments.account_events.enums import AccountEventType
from app.shared.logging import LogEvent
from app.shared.models import ApiResponse


class AccountEventResponse(ApiResponse):
    # `evt_...`: random, so ids say nothing about volume; order events by `created_at`.
    id: str
    type: AccountEventType
    # Null for an event about a deposit address, the account itself or the operator.
    invoice_id: str | None
    created_at: datetime
    data: JsonValue = Field(
        description="What the event is about, as it stood then. An event about an invoice: `invoice`, the"
        " InvoiceAccountResponse. A deposit address: `deposit_address`, the DepositAddressResponse without its payments,"
        " and the `payment` (DepositAddressPayment) or `sweep` (`transaction_hash`, `status`) the event is about."
        " `account.payout_address_changed`: `previous_payout_address` and `payout_address`. `account.monero_wallet_set`:"
        " `chain_id`. `operator.alert`: `kind`, `message`, `problem_key`, `chain_id`, `invoice_id`, `first_seen_at` and"
        " `is_reminder`. The other account events: nothing."
    )


class AccountEventsCaughtUpResponse(ApiResponse):
    """Sent once the backlog is out: what follows is new."""

    # The newest event the stream sent or resumed after; null when there is none yet.
    latest_event_id: str | None


class AccountEventPageResponse(ApiResponse):
    """``GET /events``: newest first; ``next_cursor`` (the page's last event id) fetches the older page, null once
    there is none."""

    items: list[AccountEventResponse]
    next_cursor: str | None


class ClaimedAccountEvent(BaseModel):
    """An event webhook delivery took (``AccountEventService.claim_account_events_for_webhooks``) and its account."""

    model_config = ConfigDict(frozen=True)

    account_id: int
    # The internal key, which deliveries reference; the response carries the public id.
    account_event_id: int
    account_event_response: AccountEventResponse


class StreamedAccountEvent(BaseModel):
    """An event on its way to open streams: the internal id orders and dedupes, the response is what is sent."""

    model_config = ConfigDict(frozen=True)

    account_event_id: int
    created_at: datetime
    account_event_response: AccountEventResponse


class AccountEventStreamSubscriberDropped(LogEvent):
    level = logging.WARNING
    message = "An event stream fell too far behind and was closed; its page reconnects with Last-Event-ID"
    operation = "account_event_stream"
    account_id: int
    queued_event_count: int


class AccountEventStreamSlotsUnavailable(LogEvent):
    level = logging.WARNING
    message = "Could not reach Redis for the event stream slots; the stream opened uncounted"
    operation = "account_event_stream_slot"
    step: str
