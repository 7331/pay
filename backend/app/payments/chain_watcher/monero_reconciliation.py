"""What ``reconcile`` checks on a Monero chain: enough node operators answer, the scanner keeps scanning and the watcher
keeps ticking. With no scanner set up the chain is idle on purpose, so you get a line saying so and no problem."""

from redis.exceptions import RedisError

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import MoneroChainHealth
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.models import ReconciliationCheckResult, ReconciliationFinding
from app.payments.chain_watcher.monero_scanner_health import MoneroScannerHealthService
from app.payments.chain_watcher.monero_service import MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.monero_wallets.models import MoneroScannerReader

# A credit needs a second operator to agree (PLAN.md section 14).
MINIMUM_HEALTHY_MONERO_OPERATORS = 2


class MoneroReconciliationService:
    def __init__(
        self,
        *,
        scanner_reader: MoneroScannerReader,
        heartbeat_service: WatcherHeartbeatService,
        sidecar_is_configured: bool,
    ) -> None:
        self.scanner_reader = scanner_reader
        self.heartbeat_service = heartbeat_service
        self.sidecar_is_configured = sidecar_is_configured
        self.monero_scanner_health_service = MoneroScannerHealthService()

    async def check_monero_scanner(self, chain: MoneroChainConfiguration) -> ReconciliationCheckResult:
        if not self.sidecar_is_configured:
            return ReconciliationCheckResult(
                check_name="monero_scanner",
                summary=f"{chain.name} is idle: no wallet can be set, no XMR invoice made and nothing credited",
                findings=[],
                warning="no sidecar configured (PAY_MONERO_SIDECAR_URL empty)",
            )
        findings: list[ReconciliationFinding] = []
        summary_parts: list[str] = []
        match await self.scanner_reader.read_chain_health(chain.key):
            case MoneroSidecarFailureKind():
                summary_parts.append("the scanner sidecar did not answer")
                findings.append(
                    ReconciliationFinding(
                        problem_key=f"monero_scanner_unreadable:{chain.key}",
                        alert_kind=None,
                        invoice_id=None,
                        message=f"The {chain.name} scanner sidecar did not answer: no XMR invoice can be made and "
                        "nothing is credited until it does.",
                        columns={"chain": chain.key, "problem": "sidecar_unreadable"},
                    )
                )
            case MoneroChainHealth() as chain_health:
                summary_parts.append(
                    f"tip {chain_health.tip_height} (confirmed {chain_health.confirmed_tip_height}), scanned to "
                    f"{chain_health.scanned_height}, {chain_health.healthy_operator_count} healthy node operators"
                )
                findings.extend(
                    self.monero_scanner_health_service.find_scanner_loop_problems(chain, chain_health=chain_health)
                )
                if chain_health.healthy_operator_count < MINIMUM_HEALTHY_MONERO_OPERATORS:
                    findings.append(
                        ReconciliationFinding(
                            problem_key=f"monero_operators_too_few:{chain.key}",
                            alert_kind=None,
                            invoice_id=None,
                            message=f"The {chain.name} scanner has {chain_health.healthy_operator_count} healthy node "
                            f"operators, under {MINIMUM_HEALTHY_MONERO_OPERATORS}: payments cannot be cross-checked, "
                            "so credits wait. Fix or replace nodes in chains.toml or `PAY_MONERO_NODES_<CHAIN>`.",
                            columns={
                                "chain": chain.key,
                                "problem": "operators_too_few",
                                "healthy_operators": str(chain_health.healthy_operator_count),
                            },
                        )
                    )
        maximum_age_seconds = MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS * chain.poll_interval_seconds
        try:
            seconds_since_tick = await self.heartbeat_service.find_seconds_since_last_tick(chain.key)
        except RedisError:
            seconds_since_tick = None
            summary_parts.append("heartbeat unreadable")
        else:
            summary_parts.append(
                "no completed tick" if seconds_since_tick is None else f"last tick {seconds_since_tick:.0f} s ago"
            )
        if seconds_since_tick is None or seconds_since_tick > maximum_age_seconds:
            findings.append(
                ReconciliationFinding(
                    problem_key=f"monero_watcher_silent:{chain.key}",
                    alert_kind=None,
                    invoice_id=None,
                    message=f"The {chain.name} watcher has not completed a tick with the scanner answering within "
                    f"{maximum_age_seconds:.0f} s: check the watcher and the sidecar containers' logs.",
                    columns={"chain": chain.key, "problem": "watcher_silent"},
                )
            )
        return ReconciliationCheckResult(
            check_name="monero_scanner", summary=", ".join(summary_parts), findings=findings
        )
