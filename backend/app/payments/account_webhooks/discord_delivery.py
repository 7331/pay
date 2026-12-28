"""Sends one account's Discord messages in order and stops at the first that fails or spends the rate limit, so none
overtakes an earlier one (PLAN.md section 8.4). A 404 or a wrong token means the webhook is gone and a 400 means Discord
rejects this text, so neither is sent again. The URL holds the token, so the URL and the body are never logged."""

import asyncio
from datetime import datetime

import httpx

from app.payments.account_webhooks.discord_answer_reader import DiscordAnswerReader
from app.payments.account_webhooks.discord_webhook_urls import DiscordWebhookURLTranslator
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
        self.discord_webhook_url_translator = DiscordWebhookURLTranslator()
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
            case AccountWebhookFailureReason() as failure_reason:
                outcome = AttemptOutcome(
                    delivered=False, response_status=None, failure_reason=failure_reason, receiver_host=""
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
