from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import random

RETRY_DELAYS = (
    timedelta(seconds=5),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=5),
    timedelta(hours=10),
    timedelta(hours=14),
    timedelta(hours=20),
    timedelta(hours=24),
)
RETRY_JITTER_FRACTION = 0.1
# About 3 days: a Discord message still answered 429 this long after it was queued fails.
RETRY_SCHEDULE_SPAN = sum(RETRY_DELAYS, timedelta())
# The longest a receiver's Retry-After holds one delivery: a far date is honoured for an hour, then asked again.
MAXIMUM_RETRY_AFTER = timedelta(hours=1)
# Longer numbers are not parsed (int() refuses thousands of digits): they are past the maximum anyway.
RETRY_AFTER_MAXIMUM_DIGITS = 18


class DeliveryRetrySchedule:
    """When a failed webhook or Discord delivery is tried again (delivery_service.py)."""

    def schedule_next_attempt(self, scheduled_failure_count: int, *, failed_at: datetime) -> datetime | None:
        """When to try again after the ``scheduled_failure_count``-th failure (1-based); None once the schedule is out."""
        if scheduled_failure_count > len(RETRY_DELAYS):
            return None
        delay = RETRY_DELAYS[scheduled_failure_count - 1]
        jitter = delay * random.uniform(0, RETRY_JITTER_FRACTION)  # noqa: S311  # spreads retries, not a secret
        return failed_at + delay + jitter

    def read_retry_after_until(self, retry_after_text: str | None, *, answered_at: datetime) -> datetime | None:
        """When a ``Retry-After`` (delay-seconds or an HTTP-date) lets the next attempt go, at most
        ``MAXIMUM_RETRY_AFTER`` after ``answered_at``; None when absent, unreadable or already past."""
        if not retry_after_text:
            return None
        retry_after_text = retry_after_text.strip()
        if retry_after_text.isdecimal() and len(retry_after_text) > RETRY_AFTER_MAXIMUM_DIGITS:
            wait = MAXIMUM_RETRY_AFTER
        elif retry_after_text.isdecimal():
            wait = timedelta(seconds=min(int(retry_after_text), MAXIMUM_RETRY_AFTER.total_seconds()))
        else:
            try:
                retry_after_moment = parsedate_to_datetime(retry_after_text)
            except (TypeError, ValueError, OverflowError):
                return None
            if retry_after_moment.tzinfo is None:
                retry_after_moment = retry_after_moment.replace(tzinfo=UTC)
            wait = retry_after_moment - answered_at
        if wait <= timedelta():
            return None
        return answered_at + min(wait, MAXIMUM_RETRY_AFTER)
