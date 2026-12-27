"""Wire body of an account event.

Read types of account events.

Typed log records of the account event stream. Ids only: never an event's data.
"""

from datetime import datetime
import logging

from pydantic import BaseModel, ConfigDict, JsonValue

from app.payments.account_events.enums import AccountEventType
from app.shared.logging import LogEvent
from app.shared.models import ApiResponse


class AccountEventResponse(ApiResponse):
    # `evt_...`: random, so ids say nothing about volume; order events by `created_at`.
    id: str
    type: AccountEventType
    # None for an event about the account itself (`account.payout_address_changed`).
    invoice_id: str | None
    created_at: datetime
    # The account's Invoice resource at the change; for `account.payout_address_changed`
    # `{"previous_payout_address", "payout_address"}`.
    data: JsonValue


class AccountEventsCaughtUpResponse(ApiResponse):
    """Sent once the backlog is out: what follows is new."""

    # The newest event the stream sent or resumed after; null when there is none yet.
    latest_event_id: str | None


class AccountEventPageResponse(ApiResponse):
    """``GET /events``: newest first; ``next_cursor`` (the page's last event id) fetches the older page, null once
    there is none."""

    events: list[AccountEventResponse]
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
