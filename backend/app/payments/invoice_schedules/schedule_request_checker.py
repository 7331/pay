from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import HTTPException

from app.payments.invoice_schedules.models import CreateScheduleRequest
from app.shared.enums import RequestErrorCode


class InvoiceScheduleRequestChecker:
    """Works out when a new schedule starts and ends."""

    def resolve_schedule_window(self, schedule_request: CreateScheduleRequest) -> tuple[datetime, datetime | None]:
        """When the schedule starts (now when not given) and ends; 400 for an ends_at next to
        ends_after_invoice_count, or at or before starts_at."""
        starts_at = schedule_request.starts_at.astimezone(UTC) if schedule_request.starts_at else datetime.now(UTC)
        ends_at = schedule_request.ends_at.astimezone(UTC) if schedule_request.ends_at else None
        if ends_at is not None and schedule_request.ends_after_invoice_count is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CONFLICTING_FIELDS)
        if ends_at is not None and ends_at <= starts_at:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.TIME_RANGE_INVALID)
        return starts_at, ends_at
