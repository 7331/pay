"""Sends one account's Discord messages in order and stops at the first that fails or spends the rate limit, so none
overtakes an earlier one. A 404 or a wrong token means the webhook is gone and a 400 means Discord
rejects this text, so neither is sent again. The URL holds the token, so the URL and the body are never logged."""

import asyncio
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import math
from urllib.parse import urlencode

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.payments.account_webhooks.enums import AccountWebhookFailureReason
from app.payments.account_webhooks.models import (
    AttemptOutcome,
    CheckedReceiverAddress,
    DiscordMessageAnswer,
    DiscordWebhookAddress,
)
from app.payments.account_webhooks.store import DiscordSendPauseStore
from app.payments.account_webhooks.tables import AccountWebhookDelivery
from app.payments.account_webhooks.webhook_url_checker import WebhookURLChecker


class DiscordErrorBody(BaseModel):
    """The parts read from the JSON object Discord answers an unsent message with, each as it came: a part missing or of
    another type is the reader's to judge."""

    model_config = ConfigDict(frozen=True)

    code: object = None
    retry_after: object = None
    is_global: object = Field(default=None, alias="global")


class AccountDiscordMessageSender:
    """Sends one account's claimed Discord messages in order and reads Discord's answers."""

    def __init__(
        self,
        *,
        http_client: httpx2.AsyncClient,
        e2e_discord_api_base_url: str,
        discord_send_pause_store: DiscordSendPauseStore,
        attempt_timeout_seconds: float,
        # Bounds on a wait Discord names: at least a second, at most an hour (``read_wait_seconds``); a 429 that names
        # none waits the shortest.
        minimum_rate_limit_wait_seconds: float = 1.0,
    ) -> None:
        self.http_client = http_client
        self.attempt_timeout_seconds = attempt_timeout_seconds
        self.minimum_rate_limit_wait_seconds = minimum_rate_limit_wait_seconds
        # The fork e2e's stand-in (configuration.py), a container on the stack's own network; empty: Discord.
        self.api_base_url = e2e_discord_api_base_url.rstrip("/") or "https://discord.com/api"
        self.webhook_url_checker = WebhookURLChecker(allow_private_hosts=bool(e2e_discord_api_base_url))
        self.discord_send_pause_store = discord_send_pause_store

    async def send_discord_message(
        self, delivery: AccountWebhookDelivery, *, target: DiscordWebhookAddress
    ) -> DiscordMessageAnswer:
        match await self.webhook_url_checker.resolve_receiver_address(self.build_discord_execute_webhook_url(target)):
            case AccountWebhookFailureReason() as failure_reason:
                return DiscordMessageAnswer(outcome=AttemptOutcome(failure_reason=failure_reason))
            case CheckedReceiverAddress() as checked_address:
                pass
        receiver_host = checked_address.hostname
        try:
            response = await self.http_client.post(
                checked_address.request_url,
                content=delivery.body.encode(),
                headers={
                    "Host": checked_address.host_header,
                    "Content-Type": "application/json",
                    "User-Agent": "DiscordBot (https://pay.7331.org, 1)",
                },
                extensions={"sni_hostname": checked_address.hostname},
                timeout=self.attempt_timeout_seconds,
            )
        except httpx2.TimeoutException:
            failure_reason = AccountWebhookFailureReason.TIMEOUT
        except httpx2.HTTPError:
            failure_reason = AccountWebhookFailureReason.CONNECTION_FAILED
        else:
            return self.read_discord_answer(response, receiver_host=receiver_host)
        return DiscordMessageAnswer(outcome=AttemptOutcome(failure_reason=failure_reason, receiver_host=receiver_host))

    async def send_account_discord_messages(
        self, deliveries: list[AccountWebhookDelivery], *, target: DiscordWebhookAddress
    ) -> list[DiscordMessageAnswer]:
        """What Discord answered to one account's claimed messages, sent in order until one is not delivered, the rate
        limit is spent, every send is paused or the pass's 60 s run out (the message then out counts
        as a timeout). The last answer's invalid request count and pause go to Redis after the timeout's block: every
        answer that has them ends the sends, and the timeout must not cancel them once Discord has answered."""
        answers: list[DiscordMessageAnswer] = []
        message_in_flight = False
        try:
            # An account's sends in one pass stop here: half the claim's two-minute lease, leaving the rest for
            # recording.
            async with asyncio.timeout(60.0):
                for delivery in deliveries:
                    if await self.discord_send_pause_store.is_discord_sending_paused():
                        break
                    message_in_flight = True
                    answer = await self.send_discord_message(delivery, target=target)
                    message_in_flight = False
                    answers.append(answer)
                    if answer.outcome.failure_reason is not None or answer.rate_limit_hold_until is not None:
                        break
        except TimeoutError:
            if message_in_flight:
                answers.append(
                    DiscordMessageAnswer(outcome=AttemptOutcome(failure_reason=AccountWebhookFailureReason.TIMEOUT))
                )
        if answers:
            await self.tell_redis_of_discord_answer(answers[-1])
        return answers

    async def tell_redis_of_discord_answer(self, answer: DiscordMessageAnswer) -> None:
        """Counts an invalid request and pauses every send on a global or unexplained 429 (store.py; both fail open)."""
        if answer.counts_as_invalid_request:
            await self.discord_send_pause_store.count_invalid_discord_request()
        if answer.sending_pause_seconds is not None and answer.sending_pause_reason is not None:
            await self.discord_send_pause_store.pause_discord_sending(
                pause_seconds=answer.sending_pause_seconds, reason=answer.sending_pause_reason
            )

    def build_discord_execute_webhook_url(self, target: DiscordWebhookAddress) -> str:
        """``{api_base_url}/v10/webhooks/{id}/{token}?wait=true`` (and ``&thread_id=`` when set): Discord answers once the
        message is saved (200 with the message, never read here) or with the error that kept it from being saved. With
        ``wait=false`` (its default) "a message that is not saved does not return an error", so a 204 would count as delivered a message nobody sees
        (https://github.com/discord/discord-api-docs/blob/main/developers/resources/webhook.mdx, Execute Webhook)."""
        query_parameters = {"wait": "true"}
        if target.discord_thread_id is not None:
            query_parameters["thread_id"] = target.discord_thread_id
        return (
            f"{self.api_base_url}/v10/webhooks/{target.discord_webhook_id}/"
            f"{target.discord_webhook_token.get_secret_value()}?{urlencode(query_parameters)}"
        )

    def read_wait_seconds(self, text: str | float | None) -> float | None:
        try:
            wait_seconds = float(text) if text is not None else None
        except ValueError:
            return None
        except OverflowError:  # a whole number too big for a float
            wait_seconds = math.inf
        if wait_seconds is None or math.isnan(wait_seconds):
            return None
        # A longer wait is retried after an hour and is told again.
        return min(max(wait_seconds, self.minimum_rate_limit_wait_seconds), 3600.0)

    def read_error_body(self, response: httpx2.Response) -> DiscordErrorBody | None:
        """Discord's JSON answer (an error's ``code`` and ``message``, a 429's ``retry_after`` and ``global``), else None."""
        try:
            return DiscordErrorBody.model_validate_json(response.content)
        except ValidationError:
            return None

    def read_retry_after_seconds(self, response: httpx2.Response, *, body: DiscordErrorBody | None) -> float:
        """A 429's wait: the JSON ``retry_after`` (fractional seconds), else ``Retry-After``, else the minimum."""
        wait_seconds: float | None = None
        match body:
            # A JSON true is an ``int`` to Python, and no wait; nor is a number written as text.
            case DiscordErrorBody(retry_after=bool()):
                pass
            case DiscordErrorBody(retry_after=int() | float() as retry_after):
                wait_seconds = self.read_wait_seconds(retry_after)
        if wait_seconds is None:
            wait_seconds = self.read_wait_seconds(response.headers.get("Retry-After"))
        return wait_seconds if wait_seconds is not None else self.minimum_rate_limit_wait_seconds

    def read_spent_bucket_reset_seconds(self, response: httpx2.Response) -> float | None:
        """Seconds until the bucket refills when this answer spent its last request, else None."""
        if response.headers.get("X-RateLimit-Remaining") != "0":
            return None
        wait_seconds = self.read_wait_seconds(response.headers.get("X-RateLimit-Reset-After"))
        return wait_seconds if wait_seconds is not None else self.minimum_rate_limit_wait_seconds

    def read_discord_answer(
        self,
        response: httpx2.Response,
        *,
        receiver_host: str,
        # The answers Discord counts toward its invalid request limit (rate-limits.mdx), but a 429 scoped `shared`.
        invalid_request_statuses: frozenset[int] = frozenset({401, 403, 429}),
        # Unknown Webhook, Invalid Webhook Token (opcodes-and-status-codes.mdx, "JSON Error Codes"). A tuple, not a set:
        # the code is whatever JSON value Discord sent, and a list or an object cannot be looked up in a set.
        webhook_gone_codes: tuple[int, ...] = (10015, 50027),
    ) -> DiscordMessageAnswer:
        """One answer's outcome, when the account's next message may go, and whether it counts as an invalid request or
        pauses every send (a global or unexplained 429); the caller tells Redis."""
        answered_at = datetime.now(UTC)
        status_code = response.status_code
        if 200 <= status_code < 300:
            reset_seconds = self.read_spent_bucket_reset_seconds(response)
            return DiscordMessageAnswer(
                outcome=AttemptOutcome(failure_reason=None, response_status=status_code, receiver_host=receiver_host),
                rate_limit_hold_until=(
                    answered_at + timedelta(seconds=reset_seconds) if reset_seconds is not None else None
                ),
            )
        counts_as_invalid_request = (
            status_code in invalid_request_statuses and response.headers.get("X-RateLimit-Scope") != "shared"
        )
        body = self.read_error_body(response)
        if status_code == HTTPStatus.TOO_MANY_REQUESTS:
            retry_after_seconds = self.read_retry_after_seconds(response, body=body)
            sending_pause_seconds: float | None = None
            sending_pause_reason: str | None = None
            if body is None:
                sending_pause_seconds = max(retry_after_seconds, 600.0)
                sending_pause_reason = "rate_limit_without_json_body"
            elif body.is_global is True:
                sending_pause_seconds = retry_after_seconds
                sending_pause_reason = "global_rate_limit"
            retry_at = answered_at + timedelta(seconds=retry_after_seconds)
            return DiscordMessageAnswer(
                outcome=AttemptOutcome(
                    failure_reason=AccountWebhookFailureReason.RATE_LIMITED,
                    response_status=status_code,
                    receiver_host=receiver_host,
                    retry_at=retry_at,
                ),
                rate_limit_hold_until=retry_at,
                counts_as_invalid_request=counts_as_invalid_request,
                sending_pause_seconds=sending_pause_seconds,
                sending_pause_reason=sending_pause_reason,
            )
        discord_error_code = body.code if body is not None else None
        if status_code == HTTPStatus.NOT_FOUND or discord_error_code in webhook_gone_codes:
            failure_reason = AccountWebhookFailureReason.DISCORD_WEBHOOK_DELETED
        # Webhooks posted to forum channels must have a thread_name or thread_id (opcodes-and-status-codes.mdx).
        elif status_code == HTTPStatus.BAD_REQUEST and discord_error_code == 220001:
            failure_reason = AccountWebhookFailureReason.DISCORD_THREAD_REQUIRED
        elif status_code == HTTPStatus.BAD_REQUEST:
            failure_reason = AccountWebhookFailureReason.DISCORD_MESSAGE_INVALID
        else:
            failure_reason = AccountWebhookFailureReason.HTTP_STATUS
        return DiscordMessageAnswer(
            outcome=AttemptOutcome(
                failure_reason=failure_reason, response_status=status_code, receiver_host=receiver_host
            ),
            counts_as_invalid_request=counts_as_invalid_request,
        )
