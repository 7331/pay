"""One round of watching a Monero chain: credit what the scanner found, close what ran out of time, then alert the
operator. When the scanner does not answer or has stopped scanning, nothing is credited and no sign of life is written.
While a wallet cannot be scanned nothing expires either, so no invoice closes on a payment we cannot see."""

from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import MoneroChainHealth
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.models import (
    ReconciliationFinding,
)
from app.payments.chain_watcher.monero_scanner_health import MoneroScannerHealthService
from app.payments.chain_watcher.operator_alert_recorder import OperatorAlertRecorder
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.monero_readings_service import MoneroReadingsService
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIDsParser
from app.payments.invoices.wiring import InvoiceWiring

logger = structlog.get_logger(__name__)

# The watcher counts as healthy on a Monero chain while the sidecar answered within this many poll intervals.
MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS = 3

type SessionFactory = Callable[[], AsyncSession]


class MoneroChainWatcherService:
    def __init__(
        self,
        *,
        chain: MoneroChainConfiguration,
        session_factory: SessionFactory,
        redis: Redis,
        wiring: InvoiceWiring,
    ) -> None:
        self.chain = chain
        self.session_factory = session_factory
        self.redis = redis
        self.wiring = wiring
        self.monero_scanner_health_service = MoneroScannerHealthService()
        self.heartbeat_service = WatcherHeartbeatService(redis)
        self.operator_alert_recorder = OperatorAlertRecorder(
            session_factory=session_factory,
            operator_alert_account_id=OperatorAccountIDsParser().find_operator_alert_account_id(
                wiring.invoice_settings.operator_account_ids_text
            ),
            public_base_url=wiring.public_base_url,
            chains_service=wiring.chains_service,
        )

    async def run_tick(self) -> bool:
        """One pass; True: no more work is waiting."""
        with structlog.contextvars.bound_contextvars(chain_key=self.chain.key):
            match await self.wiring.monero_sidecar.read_chain_health(self.chain.key):
                case MoneroSidecarFailureKind():
                    logger.warning(
                        "The Monero scanner sidecar did not answer its health read; this tick reads and credits nothing",
                        chain_key=self.chain.key,
                    )
                    return True
                case MoneroChainHealth() as chain_health:
                    pass
            assessment = self.monero_scanner_health_service.assess_monero_scanner_health(chain_health, chain=self.chain)
            if self.monero_scanner_health_service.is_tick_stale(assessment):
                logger.warning(
                    "The Monero scanner sidecar answered, but its scan loop has not completed a tick within 3 poll intervals; this tick reads and credits nothing",
                    chain_key=self.chain.key,
                    seconds_since_tick=int(assessment.seconds_since_tick),
                )
                return True
            wallets_are_unusable = assessment.unusable_wallet_count > 0
            if wallets_are_unusable:
                logger.error(
                    "The Monero scanner sidecar cannot open or match the view key of watched wallets and holds its scan until they are fixed (its log names them: monero_wallet_unusable); no invoice of the chain expires and no heartbeat is written meanwhile",
                    chain_key=self.chain.key,
                    unusable_wallet_count=assessment.unusable_wallet_count,
                )
            if self.monero_scanner_health_service.is_scan_behind(assessment):
                logger.warning(
                    "The Monero scanner sidecar's scan trails its tip; payments in the unscanned blocks are not seen yet",
                    chain_key=self.chain.key,
                    scanned_height=chain_health.scanned_height,
                    tip_height=chain_health.tip_height,
                )
            async with self.session_factory() as session, session.begin():
                readings_service = MoneroReadingsService(session, redis=self.redis, wiring=self.wiring)
                held_invoice_ids = await readings_service.apply_monero_payments(
                    self.chain, confirmed_tip_height=chain_health.confirmed_tip_height
                )
                await readings_service.apply_late_monero_payments(self.chain)
                if not wallets_are_unusable:
                    await readings_service.expire_and_close_monero_invoices(
                        self.chain, confirmed_tip_height=chain_health.confirmed_tip_height
                    )
            alert_findings = [
                self.build_cross_check_mismatch_finding(invoice_id) for invoice_id in held_invoice_ids
            ] + [
                finding
                for finding in self.monero_scanner_health_service.find_scanner_loop_problems(
                    self.chain, chain_health=chain_health
                )
                if finding.alert_kind is not None
            ]
            if alert_findings:
                await self.operator_alert_recorder.record_new_findings(alert_findings, chain_key=self.chain.key)
            if wallets_are_unusable:
                return True
            try:
                await self.heartbeat_service.record_completed_tick(self.chain.key)
            except RedisError:
                logger.warning(
                    "The watcher's heartbeat could not be written to Redis; the container healthcheck will see it stale",
                    chain_key=self.chain.key,
                )
        return True

    def build_cross_check_mismatch_finding(self, invoice_id: str) -> ReconciliationFinding:
        return ReconciliationFinding(
            problem_key=f"monero_cross_check_mismatch:{invoice_id}",
            alert_kind="monero_cross_check_mismatch",
            invoice_id=invoice_id,
            message=f"A {self.chain.name} payment to invoice {invoice_id} failed its check on a second node operator "
            "(the transaction, its block or its amount differ), so the invoice is held at confirming and nothing is "
            "credited. Compare the transaction on nodes of two operators and settle it with the receiver.",
            columns={"chain": self.chain.key, "invoice": invoice_id},
        )
