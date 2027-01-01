"""Whether the Monero scanner can be trusted right now, for the watcher's ticks and for ``reconcile``. It answers from
memory, so an answer does not mean it is still scanning: we also look at when it last finished a round. With no scanner
set up the chain is idle on purpose, which ``reconcile`` says and does not count as a problem."""

from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import MoneroChainHealth
from app.payments.chain_watcher.models import ReconciliationCheckResult
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.wiring_models import InvoiceWiring
from app.payments.settlements.models import ReconciliationFinding


class MoneroScannerHealthService:
    def __init__(
        self,
        redis: Redis,
        *,
        wiring: InvoiceWiring,
        # About 20 minutes of mainnet blocks.
        scan_lag_warning_blocks: int = 10,
    ) -> None:
        self.wiring = wiring
        self.scan_lag_warning_blocks = scan_lag_warning_blocks
        self.heartbeat_service = WatcherHeartbeatService(redis)

    def count_seconds_since(self, moment: datetime) -> float:
        return max((datetime.now(UTC) - moment).total_seconds(), 0.0)

    def get_maximum_tick_age_seconds(self, chain: MoneroChainConfiguration) -> float:
        # The sidecar's own `ok` uses the same 3 poll intervals (monero/scanner/src/chain_health.rs).
        return 3 * chain.poll_interval_seconds

    def find_stale_tick_age_seconds(
        self, chain: MoneroChainConfiguration, *, chain_health: MoneroChainHealth
    ) -> float | None:
        if (
            seconds_since_tick := self.count_seconds_since(chain_health.last_completed_tick_at)
        ) > self.get_maximum_tick_age_seconds(chain):
            return seconds_since_tick
        return None

    def is_scan_behind(self, chain_health: MoneroChainHealth) -> bool:
        return (
            chain_health.scanned_height is None
            or chain_health.tip_height - chain_health.scanned_height > self.scan_lag_warning_blocks
        )

    def find_scanner_loop_problems(
        self, chain: MoneroChainConfiguration, *, chain_health: MoneroChainHealth
    ) -> list[ReconciliationFinding]:
        findings: list[ReconciliationFinding] = []
        if (stale_tick_age_seconds := self.find_stale_tick_age_seconds(chain, chain_health=chain_health)) is not None:
            findings.append(
                ReconciliationFinding(
                    problem_key=f"monero_scanner_stalled:{chain.key}",
                    message=f"The {chain.name} scanner sidecar answers, but its scan loop last completed a tick "
                    f"{stale_tick_age_seconds:.0f} s ago: nothing is credited until it "
                    "ticks again. Check its log for monero_scan_tick_failed.",
                    columns={"chain": chain.key, "problem": "scanner_stalled"},
                )
            )
        if chain_health.unusable_wallet_count > 0:
            findings.append(
                ReconciliationFinding(
                    problem_key=f"monero_wallets_unusable:{chain.key}",
                    alert_kind="monero_wallets_unusable",
                    message=f"The {chain.name} scanner cannot open or match the view key of "
                    f"{chain_health.unusable_wallet_count} watched wallets and holds its scan for them: no new payment "
                    "is seen on this chain and no invoice of it expires until they are fixed. Its log names them "
                    "(monero_wallet_unusable); a changed PAY_INVOICE_SALT_SEED is the usual cause.",
                    columns={
                        "chain": chain.key,
                        "problem": "wallets_unusable",
                        "unusable_wallets": str(chain_health.unusable_wallet_count),
                    },
                )
            )
        if chain_health.confirmed_tip_lagging_since is not None and (
            lagging_seconds := self.count_seconds_since(chain_health.confirmed_tip_lagging_since)
        ) > self.get_maximum_tick_age_seconds(chain):
            findings.append(
                ReconciliationFinding(
                    problem_key=f"monero_confirmed_tip_lagging:{chain.key}",
                    alert_kind="monero_confirmed_tip_lagging",
                    message=f"The {chain.name} confirmed tip ({chain_health.confirmed_tip_height}) has trailed the tip "
                    f"({chain_health.tip_height}) by more than 3 blocks, or been unknown, for "
                    f"{lagging_seconds:.0f} s: no node of a second operator keeps up, so "
                    "no payment on this chain becomes final. Fix or replace nodes in chains.toml or "
                    "`PAY_MONERO_NODES_<CHAIN>`.",
                    columns={
                        "chain": chain.key,
                        "problem": "confirmed_tip_lagging",
                        "tip": str(chain_health.tip_height),
                        "confirmed_tip": str(chain_health.confirmed_tip_height),
                    },
                )
            )
        if self.is_scan_behind(chain_health):
            findings.append(
                ReconciliationFinding(
                    problem_key=f"monero_scanner_behind:{chain.key}",
                    message=f"The {chain.name} scanner has scanned to block {chain_health.scanned_height}, more than "
                    f"{self.scan_lag_warning_blocks} blocks behind its tip {chain_health.tip_height}: payments in "
                    "the blocks between are not seen yet.",
                    columns={"chain": chain.key, "problem": "scanner_behind"},
                )
            )
        return findings

    async def check_monero_scanner(
        self,
        chain: MoneroChainConfiguration,
        *,
        # A credit needs a second operator to agree.
        minimum_healthy_monero_operators: int = 2,
    ) -> ReconciliationCheckResult:
        if not self.wiring.monero_sidecar.base_url:
            return ReconciliationCheckResult(
                check_name="monero_scanner",
                summary=f"{chain.name} is idle: no wallet can be set, no XMR invoice made and nothing credited",
                findings=[],
                warning="no sidecar configured (PAY_MONERO_SIDECAR_URL empty)",
            )
        findings: list[ReconciliationFinding] = []
        summary_parts: list[str] = []
        match await self.wiring.monero_sidecar.read_chain_health(chain.key):
            case MoneroSidecarFailureKind():
                summary_parts.append("the scanner sidecar did not answer")
                findings.append(
                    ReconciliationFinding(
                        problem_key=f"monero_scanner_unreadable:{chain.key}",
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
                findings.extend(self.find_scanner_loop_problems(chain, chain_health=chain_health))
                if (
                    not chain_health.trusted_node_is_healthy
                    and chain_health.healthy_operator_count < minimum_healthy_monero_operators
                ):
                    findings.append(
                        ReconciliationFinding(
                            problem_key=f"monero_operators_too_few:{chain.key}",
                            message=f"The {chain.name} scanner has {chain_health.healthy_operator_count} healthy node "
                            f"operators, under {minimum_healthy_monero_operators}: payments cannot be cross-checked, "
                            "so credits wait. Fix or replace nodes in chains.toml or `PAY_MONERO_NODES_<CHAIN>`, or add "
                            "your own in `PAY_TRUSTED_MONERO_NODE_URLS_<CHAIN>`.",
                            columns={
                                "chain": chain.key,
                                "problem": "operators_too_few",
                                "healthy_operators": str(chain_health.healthy_operator_count),
                            },
                        )
                    )
        maximum_age_seconds = self.heartbeat_service.get_maximum_heartbeat_age_seconds(chain)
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
                    message=f"The {chain.name} watcher has not completed a tick with the scanner answering within "
                    f"{maximum_age_seconds:.0f} s: check the watcher and the sidecar containers' logs.",
                    columns={"chain": chain.key, "problem": "watcher_silent"},
                )
            )
        return ReconciliationCheckResult(
            check_name="monero_scanner", summary=", ".join(summary_parts), findings=findings
        )
