"""MoneroChainWatcherService: one Monero chain's watcher tick (PLAN.md section 14), every ``poll_interval_seconds``.

The scanner is a Rust sidecar that follows the chain and the pool and writes found outputs to ``monero_payments``;
this tick credits them. In order:

1. The sidecar's health read (``MoneroScannerReader.read_chain_health``) gives the tip height and the confirmed tip
   (the lower of the sidecar's tip and a second operator's, which final counting reads). Without an answer, or when
   the sidecar's own scan loop has not completed a tick within 3 poll intervals (``monero_scanner_health.py``: it
   would answer a stale tip), the tick reads and credits nothing (``MoneroScannerUnreadable``,
   ``MoneroScannerStalled``) and writes no heartbeat, so the container healthcheck turns unhealthy once that lasts
   ``MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS`` poll intervals. A scan trailing the tip is logged and the tick goes on.
   Unusable wallets (the sidecar holds its scan for them, so a payment on its way may be unseen) are logged and the
   tick goes on without the clock and without the heartbeat (steps 2 and 4), so no invoice expires on a payment
   nobody can see and the API's ``watcher_not_ticking`` fires after 120 s.
2. In one transaction: the open invoices' rows are credited, uncredited after a reorg and counted at final
   (``MoneroReadingsService.apply_monero_payments``), outputs that reached a recently closed invoice are marked late,
   then invoices are expired and closed by the clock (not while a wallet is unusable).
3. After the transaction commits, operator alerts (``OperatorAlertRecorder``, once a problem, then at the reminder cadence): a
   disagreeing check on a second operator (``monero_cross_check_mismatch``, per invoice), and the sidecar findings
   with an alert kind (``MoneroScannerHealthService.find_scanner_loop_problems``: unusable wallets, a confirmed tip
   that lags).
4. The heartbeat, unless a wallet is unusable.

It has no RPC client, no operator key, no sweep and no refund: the receiver's own wallet is the destination. Its reads
grow with the open XMR invoices only, as an EVM tick's do with the watched deposits.
"""

from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import MoneroChainHealth
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.models import (
    MoneroScannerBehind,
    MoneroScannerStalled,
    MoneroScannerUnreadable,
    MoneroWalletsUnusable,
    ReconciliationFinding,
    WatcherHeartbeatNotWritten,
)
from app.payments.chain_watcher.monero_scanner_health import MoneroScannerHealthService
from app.payments.chain_watcher.operator_alert_recorder import OperatorAlertRecorder
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.monero_readings_service import MoneroReadingsService
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIdsParser
from app.payments.invoices.wiring import InvoiceWiring
from app.shared.logging import EventLogger, LogContext

logger = EventLogger(__name__)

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
            operator_alert_account_id=OperatorAccountIdsParser().find_operator_alert_account_id(
                wiring.invoice_settings.operator_account_ids_text
            ),
            public_base_url=wiring.public_base_url,
            chains_service=wiring.chains_service,
        )

    async def run_tick(self) -> bool:
        """One pass; True: no more work is waiting."""
        with logger.bound_log_context(LogContext(chain_key=self.chain.key)):
            match await self.wiring.monero_sidecar.read_chain_health(self.chain.key):
                case MoneroSidecarFailureKind():
                    logger.emit(MoneroScannerUnreadable(chain_key=self.chain.key))
                    return True
                case MoneroChainHealth() as chain_health:
                    pass
            assessment = self.monero_scanner_health_service.assess_monero_scanner_health(chain_health, chain=self.chain)
            if self.monero_scanner_health_service.is_tick_stale(assessment):
                logger.emit(
                    MoneroScannerStalled(
                        chain_key=self.chain.key, seconds_since_tick=int(assessment.seconds_since_tick)
                    ),
                )
                return True
            wallets_are_unusable = assessment.unusable_wallet_count > 0
            if wallets_are_unusable:
                logger.emit(
                    MoneroWalletsUnusable(
                        chain_key=self.chain.key, unusable_wallet_count=assessment.unusable_wallet_count
                    ),
                )
            if self.monero_scanner_health_service.is_scan_behind(assessment):
                logger.emit(
                    MoneroScannerBehind(
                        chain_key=self.chain.key,
                        scanned_height=chain_health.scanned_height,
                        tip_height=chain_health.tip_height,
                    ),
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
                logger.emit(WatcherHeartbeatNotWritten(chain_key=self.chain.key))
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
