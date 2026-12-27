"""What Discord's answer to a message means for it, for the account's next messages and for every send; discord_delivery.py
says why, answer by answer."""

from datetime import UTC, datetime, timedelta
import math

import httpx
from pydantic import ConfigDict, TypeAdapter, ValidationError

from app.payments.account_webhooks.enums import AccountWebhookFailureReason
from app.payments.account_webhooks.models import AttemptOutcome, DiscordErrorBody, DiscordMessageAnswer
from app.payments.account_webhooks.store import UNEXPLAINED_RATE_LIMIT_PAUSE_SECONDS

# Unknown Webhook, Invalid Webhook Token (opcodes-and-status-codes.mdx, "JSON Error Codes").
DISCORD_WEBHOOK_GONE_CODES = frozenset({10015, 50027})
# Webhooks posted to forum channels must have a thread_name or thread_id (opcodes-and-status-codes.mdx).
DISCORD_THREAD_REQUIRED_CODE = 220001
TOO_MANY_REQUESTS_STATUS = 429
BAD_REQUEST_STATUS = 400
NOT_FOUND_STATUS = 404
# The answers Discord counts toward its invalid request limit (rate-limits.mdx), but a 429 scoped `shared`.
INVALID_REQUEST_STATUSES = frozenset({401, 403, 429})
SHARED_RATE_LIMIT_SCOPE = "shared"
# Bounds on a wait Discord names: at least a second, at most an hour (a longer one is retried after an hour and is
# told again); a 429 that names none waits the shortest.
MINIMUM_RATE_LIMIT_WAIT_SECONDS = 1.0
MAXIMUM_RATE_LIMIT_WAIT_SECONDS = 3600.0
# Strict: a JSON true or a number written as text is no wait.
NUMBER_ADAPTER = TypeAdapter(int | float, config=ConfigDict(strict=True))


class DiscordAnswerReader:
    """Reads one answer of Discord's Execute Webhook."""

    def read_wait_seconds(self, text: str | float | None) -> float | None:
        try:
            wait_seconds = float(text) if text is not None else None
        except ValueError:
            return None
        if wait_seconds is None or math.isnan(wait_seconds):
            return None
        return min(max(wait_seconds, MINIMUM_RATE_LIMIT_WAIT_SECONDS), MAXIMUM_RATE_LIMIT_WAIT_SECONDS)

    def read_error_body(self, response: httpx.Response) -> DiscordErrorBody | None:
        """Discord's JSON answer (an error's ``code`` and ``message``, a 429's ``retry_after`` and ``global``), else None."""
        try:
            return DiscordErrorBody.model_validate(response.json())
        except ValueError:
            return None

    def read_retry_after_seconds(self, response: httpx.Response, *, body: DiscordErrorBody | None) -> float:
        """A 429's wait: the JSON ``retry_after`` (fractional seconds), else ``Retry-After``, else the minimum."""
        try:
            body_retry_after = NUMBER_ADAPTER.validate_python(body.retry_after if body is not None else None)
        except ValidationError:
            wait_seconds = self.read_wait_seconds(response.headers.get("Retry-After"))
        else:
            wait_seconds = self.read_wait_seconds(body_retry_after)
        return wait_seconds if wait_seconds is not None else MINIMUM_RATE_LIMIT_WAIT_SECONDS

    def read_spent_bucket_reset_seconds(self, response: httpx.Response) -> float | None:
        """Seconds until the bucket refills when this answer spent its last request, else None."""
        if response.headers.get("X-RateLimit-Remaining") != "0":
            return None
        return (
            self.read_wait_seconds(response.headers.get("X-RateLimit-Reset-After")) or MINIMUM_RATE_LIMIT_WAIT_SECONDS
        )

    def read_discord_answer(self, response: httpx.Response, *, receiver_host: str) -> DiscordMessageAnswer:
        """One answer's outcome, when the account's next message may go, and whether it counts as an invalid request or
        pauses every send (a global or unexplained 429); the caller tells Redis."""
        answered_at = datetime.now(UTC)
        status_code = response.status_code
        if 200 <= status_code < 300:
            reset_seconds = self.read_spent_bucket_reset_seconds(response)
            return DiscordMessageAnswer(
                outcome=AttemptOutcome(
                    delivered=True, response_status=status_code, failure_reason=None, receiver_host=receiver_host
                ),
                rate_limit_hold_until=(
                    answered_at + timedelta(seconds=reset_seconds) if reset_seconds is not None else None
                ),
            )
        counts_as_invalid_request = (
            status_code in INVALID_REQUEST_STATUSES
            and response.headers.get("X-RateLimit-Scope") != SHARED_RATE_LIMIT_SCOPE
        )
        body = self.read_error_body(response)
        if status_code == TOO_MANY_REQUESTS_STATUS:
            retry_after_seconds = self.read_retry_after_seconds(response, body=body)
            sending_pause_seconds: float | None = None
            sending_pause_reason: str | None = None
            if body is None:
                sending_pause_seconds = max(retry_after_seconds, UNEXPLAINED_RATE_LIMIT_PAUSE_SECONDS)
                sending_pause_reason = "rate_limit_without_json_body"
            elif body.is_global is True:
                sending_pause_seconds = retry_after_seconds
                sending_pause_reason = "global_rate_limit"
            retry_at = answered_at + timedelta(seconds=retry_after_seconds)
            return DiscordMessageAnswer(
                outcome=AttemptOutcome(
                    delivered=False,
                    response_status=status_code,
                    failure_reason=AccountWebhookFailureReason.RATE_LIMITED,
                    receiver_host=receiver_host,
                    retry_at=retry_at,
                ),
                rate_limit_hold_until=retry_at,
                counts_as_invalid_request=counts_as_invalid_request,
                sending_pause_seconds=sending_pause_seconds,
                sending_pause_reason=sending_pause_reason,
            )
        discord_error_code = body.code if body is not None else None
        if status_code == NOT_FOUND_STATUS or discord_error_code in DISCORD_WEBHOOK_GONE_CODES:
            failure_reason = AccountWebhookFailureReason.DISCORD_WEBHOOK_DELETED
        elif status_code == BAD_REQUEST_STATUS and discord_error_code == DISCORD_THREAD_REQUIRED_CODE:
            failure_reason = AccountWebhookFailureReason.DISCORD_THREAD_REQUIRED
        elif status_code == BAD_REQUEST_STATUS:
            failure_reason = AccountWebhookFailureReason.DISCORD_REFUSED_MESSAGE
        else:
            failure_reason = AccountWebhookFailureReason.HTTP_STATUS
        return DiscordMessageAnswer(
            outcome=AttemptOutcome(
                delivered=False, response_status=status_code, failure_reason=failure_reason, receiver_host=receiver_host
            ),
            rate_limit_hold_until=None,
            counts_as_invalid_request=counts_as_invalid_request,
        )
