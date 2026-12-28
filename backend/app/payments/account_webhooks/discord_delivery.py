"""Sending an account's claimed Discord messages (2026-10-13; PLAN.md section 8.4).

Each is a POST of its stored JSON body to Execute Webhook (discord_webhook_urls.py), through the same resolve-and-check
as a webhook (receiver_address_resolver.py), no redirects, ``ATTEMPT_TIMEOUT_SECONDS``. One account's messages go one after
another, in event order, and stop at the first that is not delivered or that spends the webhook's rate limit: the rest
are held back unsent, due when the account's sends may go again (delivery_service.py), so none overtakes an earlier
one. The whole of an account's sends stops at ``DISCORD_SENDS_TIMEOUT_SECONDS``, well inside the claim's lease, and the
rest are held back the same way. Discord's answers
(https://github.com/discord/discord-api-docs/blob/main/developers/topics/rate-limits.mdx):

- 2xx: delivered (``wait=true`` answers 200 once the message is saved). When ``X-RateLimit-Remaining`` is 0, the account's next messages wait
  until ``X-RateLimit-Reset-After`` seconds from now ("should parse response headers to prevent hitting the limit").
- 429: retried after the body's ``retry_after`` (else the ``Retry-After`` header), outside the retry schedule, and the
  account's next messages wait as long ("rely on the ``Retry-After`` header or ``retry_after`` field"). ``"global":
  true``, or no JSON body, pauses every account's sends (store.py).
- Any 404, or JSON ``code`` 10015 (Unknown Webhook) or 50027 (Invalid Webhook Token, which comes with a 401)
  (https://github.com/discord/discord-api-docs/blob/main/developers/topics/opcodes-and-status-codes.mdx, "JSON Error
  Codes"): the webhook (or the thread it posts to) was deleted or its token is wrong. "If a webhook returns a 404
  status you should not attempt to use it again - repeated attempts to do so will result in a temporary restriction"
  (rate-limits.mdx), so the delivery fails at once and the loop marks the webhook deleted (discord_service.py);
  nothing more is sent to it.
- 400: Discord refused this message's body. Sending the same body again gets the same answer, so it fails at once
  instead of holding the account's later messages for the whole retry schedule. JSON ``code`` 220001 ("Webhooks
  posted to forum channels must have a thread_name or thread_id") is named apart, so /settings can say to paste the
  URL with ``?thread_id=``.
- Anything else (5xx, a 401 or 403 without one of those codes, a timeout): a failure on the retry schedule.

A 401, 403 or 429 not scoped ``shared`` counts toward Discord's invalid request limit per IP (store.py). Clients must
send ``User-Agent: DiscordBot ($url, $versionNumber)`` (reference.mdx, "User Agent"). Nothing logs the URL (it carries
the token) or the body.
"""

import asyncio
from datetime import datetime

import httpx

from app.payments.account_webhooks.discord_answer_reader import DiscordAnswerReader
from app.payments.account_webhooks.discord_webhook_urls import DiscordWebhookUrlTranslator
from app.payments.account_webhooks.enums import AccountWebhookFailureReason
from app.payments.account_webhooks.models import (
    AccountDiscordSendResult,
    AttemptOutcome,
    CheckedReceiverAddress,
    DiscordDeliveryTarget,
    DiscordMessageAnswer,
)
from app.payments.account_webhooks.receiver_address_resolver import ReceiverAddressResolver
from app.payments.account_webhooks.store import DiscordSendPauseStore
from app.payments.account_webhooks.tables import AccountWebhookDelivery

ATTEMPT_TIMEOUT_SECONDS = 15.0
# An account's sends in one pass stop here: half the claim's two-minute lease, leaving the rest for recording.
DISCORD_SENDS_TIMEOUT_SECONDS = 60.0
DISCORD_USER_AGENT = "DiscordBot (https://pay.7331.org, 1)"


class AccountDiscordMessageSender:
    """Sends one account's claimed Discord messages in order."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        api_base_url: str,
        allow_private_hosts: bool,
        discord_send_pause_store: DiscordSendPauseStore,
    ) -> None:
        self.http_client = http_client
        self.api_base_url = api_base_url
        self.receiver_address_resolver = ReceiverAddressResolver(allow_private_hosts=allow_private_hosts)
        self.discord_send_pause_store = discord_send_pause_store
        self.discord_webhook_url_translator = DiscordWebhookUrlTranslator()
        self.discord_answer_reader = DiscordAnswerReader()

    async def send_discord_message(
        self, delivery: AccountWebhookDelivery, *, target: DiscordDeliveryTarget
    ) -> DiscordMessageAnswer:
        """One message."""
        execute_webhook_url = self.discord_webhook_url_translator.build_discord_execute_webhook_url(
            target.discord_webhook_id,
            discord_webhook_token=target.discord_webhook_token,
            discord_thread_id=target.discord_thread_id,
            api_base_url=self.api_base_url,
        )
        match await self.receiver_address_resolver.resolve_receiver_address(execute_webhook_url):
            case AccountWebhookFailureReason() as refusal_reason:
                outcome = AttemptOutcome(
                    delivered=False, response_status=None, failure_reason=refusal_reason, receiver_host=""
                )
                return DiscordMessageAnswer(outcome=outcome, rate_limit_hold_until=None)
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
                    "User-Agent": DISCORD_USER_AGENT,
                },
                extensions={"sni_hostname": checked_address.hostname} if checked_address.scheme == "https" else {},
                timeout=ATTEMPT_TIMEOUT_SECONDS,
            )
        except httpx.TimeoutException:
            failure_reason = AccountWebhookFailureReason.TIMEOUT
        except httpx.HTTPError:
            failure_reason = AccountWebhookFailureReason.CONNECTION_FAILED
        else:
            return self.discord_answer_reader.read_discord_answer(response, receiver_host=receiver_host)
        outcome = AttemptOutcome(
            delivered=False, response_status=None, failure_reason=failure_reason, receiver_host=receiver_host
        )
        return DiscordMessageAnswer(outcome=outcome, rate_limit_hold_until=None)

    async def send_account_discord_messages(
        self, deliveries: list[AccountWebhookDelivery], *, target: DiscordDeliveryTarget
    ) -> AccountDiscordSendResult:
        """One account's claimed messages in order, until one is not delivered, the rate limit is spent, every send is
        paused or ``DISCORD_SENDS_TIMEOUT_SECONDS`` runs out (the message then out counts as a timeout). The last answer's
        invalid request count and pause go to Redis after the timeout's block: every answer that has them ends the sends,
        and the timeout must not cancel them once Discord has answered."""
        attempted_outcomes: list[AttemptOutcome] = []
        rate_limit_hold_until: datetime | None = None
        last_answer: DiscordMessageAnswer | None = None
        message_in_flight = False
        try:
            async with asyncio.timeout(DISCORD_SENDS_TIMEOUT_SECONDS):
                for delivery in deliveries:
                    if await self.discord_send_pause_store.is_discord_sending_paused():
                        break
                    message_in_flight = True
                    last_answer = await self.send_discord_message(delivery, target=target)
                    message_in_flight = False
                    attempted_outcomes.append(last_answer.outcome)
                    rate_limit_hold_until = last_answer.rate_limit_hold_until
                    if not last_answer.outcome.delivered or rate_limit_hold_until is not None:
                        break
        except TimeoutError:
            if message_in_flight:
                attempted_outcomes.append(
                    AttemptOutcome(
                        delivered=False,
                        response_status=None,
                        failure_reason=AccountWebhookFailureReason.TIMEOUT,
                        receiver_host="",
                    )
                )
        if last_answer is not None:
            await self.tell_redis_of_discord_answer(last_answer)
        return AccountDiscordSendResult(
            attempted_outcomes=attempted_outcomes, rate_limit_hold_until=rate_limit_hold_until
        )

    async def tell_redis_of_discord_answer(self, answer: DiscordMessageAnswer) -> None:
        """Counts an invalid request and pauses every send on a global or unexplained 429 (store.py; both fail open)."""
        if answer.counts_as_invalid_request:
            await self.discord_send_pause_store.count_invalid_discord_request()
        if answer.sending_pause_seconds is not None and answer.sending_pause_reason is not None:
            await self.discord_send_pause_store.pause_discord_sending(
                pause_seconds=answer.sending_pause_seconds, reason=answer.sending_pause_reason
            )
