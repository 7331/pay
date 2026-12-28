from datetime import UTC, datetime, timedelta

from app.payments.invoices.request_value_requirement import RequestValueRequirement

# A time a request sets lies within this of now, so a typo of a year never reaches the database or the period
# arithmetic.
MAXIMUM_REQUEST_TIME_DISTANCE = timedelta(days=5 * 366)


class RequestTimeBounds(RequestValueRequirement[datetime]):
    """Annotates a time a request sets: near enough to now, and in UTC."""

    def require(self, value: datetime) -> datetime:
        """A time without a zone is UTC, as everywhere in the API."""
        moment_in_utc = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        if abs(moment_in_utc - datetime.now(UTC)) > MAXIMUM_REQUEST_TIME_DISTANCE:
            raise ValueError("must be within 5 years of now")
        return moment_in_utc
