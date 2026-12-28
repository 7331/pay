"""What the API checks for the operator, once a minute each: that the watcher still runs, since a dead watcher cannot
report itself, and that ip-api still takes the sign-up screening key, which is prepaid and expires without notice. When
Redis does not answer nothing is reported, because a dead Redis looks the same as a dead watcher."""

import re
import time

from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.postgres.client import SessionFactory
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.operator_alert_recorder import (
    IP_API_KEY_ALERT_PROBLEM_CLEARED_AFTER,
    OperatorAlertRecorder,
)
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.models import ReconciliationFinding
from app.payments.sign_up_screening.service import SignUpScreeningService

logger = structlog.get_logger(__name__)

API_ALERT_CHECK_INTERVAL_SECONDS = 60
# Twice the container healthcheck's limit (WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS): a deploy that recreates the watcher
# (about a minute with its lock and RPC checks) does not alert, a watcher down for two minutes does.
WATCHER_SILENT_ALERT_AFTER_SECONDS = 120
IP_API_MESSAGE_MARKUP_PATTERN = re.compile(r"[\[\]<>`]")
IP_API_KEY_REJECTED_ALERT_KIND = "ip_api_key_rejected"


class APIAlertChecks:
    def __init__(
        self,
        *,
        redis: Redis,
        session_factory: SessionFactory,
        wiring: InvoiceWiring,
    ) -> None:
        self.heartbeat_service = WatcherHeartbeatService(redis)
        self.watched_chains = [
            chain
            for chain in (*wiring.chains_service.evm_chains, *wiring.chains_service.monero_chains)
            if self.heartbeat_service.is_watched(
                chain, monero_sidecar_is_configured=bool(wiring.monero_sidecar.base_url)
            )
        ]
        self.sign_up_screening_service = SignUpScreeningService(
            redis, ip_api_client=None, settings=wiring.screening_settings
        )
        self.operator_alert_recorder = OperatorAlertRecorder(
            session_factory=session_factory,
            invoice_settings=wiring.invoice_settings,
            public_base_url=wiring.public_base_url,
            chains_service=wiring.chains_service,
        )
        self.check_interval_seconds = min(
            (chain.operator_check_interval_seconds for chain in self.watched_chains),
            default=API_ALERT_CHECK_INTERVAL_SECONDS,
        )
        self.started_monotonic = time.monotonic()

    async def check_watcher_heartbeats(self) -> None:
        """One pass: an alert for each watched chain whose watcher has not completed a tick lately."""
        # A stack that is just starting gets time for its first tick.
        if time.monotonic() - self.started_monotonic < WATCHER_SILENT_ALERT_AFTER_SECONDS:
            return
        for chain in self.watched_chains:
            try:
                seconds_since_tick = await self.heartbeat_service.find_seconds_since_last_tick(chain.key)
            except RedisError:
                logger.warning(
                    "The API could not read the watcher's heartbeat from Redis; this liveness check is skipped",
                    chain_key=chain.key,
                )
                continue
            if seconds_since_tick is not None and seconds_since_tick <= WATCHER_SILENT_ALERT_AFTER_SECONDS:
                continue
            match chain:
                case MoneroChainConfiguration():
                    stalled_work_text = (
                        "no payment is confirmed or credited until it runs again (`docker inspect` the watcher and "
                        "the xmr-scanner containers, then their logs)."
                    )
                case _:
                    stalled_work_text = (
                        "no payment is confirmed, swept or refunded until it runs again (`docker inspect` its "
                        "container, then its log)."
                    )
            silence_text = (
                "in the last 15 minutes, or ever (no heartbeat in Redis)"
                if seconds_since_tick is None
                else f"for {round(seconds_since_tick / 60)} minutes"
            )
            await self.operator_alert_recorder.record_new_findings(
                [
                    ReconciliationFinding(
                        problem_key=f"watcher_not_ticking:{chain.key}",
                        alert_kind="watcher_not_ticking",
                        message=f"The {chain.name} watcher has not completed a tick {silence_text}: {stalled_work_text}",
                        columns={"chain": chain.key},
                    )
                ],
                chain_key=chain.key,
            )

    async def check_ip_api_key_rejection(self) -> None:
        """One pass: an alert when ip-api rejected the screening key within the marker's TTL."""
        try:
            ip_api_message = await self.sign_up_screening_service.find_recent_ip_api_key_rejection()
        except RedisError:
            logger.warning("The API could not read the ip-api key rejection marker from Redis; this check is skipped")
            return
        if ip_api_message is None:
            return
        # ip-api's own words, not ours: without brackets and backticks no masked link, tag or code span renders in
        # Discord, where an operator alert's text is not escaped (discord_messages.py).
        ip_api_text = IP_API_MESSAGE_MARKUP_PATTERN.sub("", ip_api_message)
        ip_api_says = f' (ip-api says "{ip_api_text}")' if ip_api_text else ""
        await self.operator_alert_recorder.record_new_findings(
            [
                ReconciliationFinding(
                    problem_key=IP_API_KEY_REJECTED_ALERT_KIND,
                    alert_kind=IP_API_KEY_REJECTED_ALERT_KIND,
                    message=f"ip-api rejected the sign-up screening key{ip_api_says}: until PAY_IP_API_KEY is renewed "
                    "or replaced in the deploy .env, screening admits every sign-up unchecked (or lets nobody sign up "
                    "if PAY_SCREENING_FAIL_CLOSED is on).",
                    columns={"kind": IP_API_KEY_REJECTED_ALERT_KIND},
                )
            ],
            chain_key=None,
            problem_cleared_after=IP_API_KEY_ALERT_PROBLEM_CLEARED_AFTER,
        )
