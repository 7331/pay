"""The watcher's own read types: what one tick works out before it writes (PLAN.md section 5).

Typed log records of the chain watcher.
"""

from datetime import datetime
import logging

from pydantic import BaseModel, ConfigDict

from app.payments.chain_watcher.enums import RescanTier
from app.payments.invoices.models import (
    AttributedPayment,
    AttributedStrayPayment,
    CanonicalTransactionPayments,
    DepositCreationPosition,
    DepositCreationRange,
    FinalPaymentBlock,
    WatchedDeposit,
)
from app.payments.static_deposit_addresses.models import ScannedStaticDeposit
from app.shared.logging import LogEvent


class ResolvedFinality(BaseModel):
    """What the canonical chain says about rows whose block is now final: rows confirmed where they are, transactions
    rebuilt from their receipts, and rows with no transaction whose block left the chain."""

    confirmed: dict[int, FinalPaymentBlock]
    canonical_transactions: list[CanonicalTransactionPayments]
    rows_off_chain: list[int]


class NativeAttribution(BaseModel):
    """Native money into watched deposits found this tick: payments of native invoices, and native stray payments
    into token invoices' deposits (INC-001)."""

    payments: list[AttributedPayment]
    stray_payments: list[AttributedStrayPayment]


class NativeRiseSelection(BaseModel):
    """The watched deposits whose native balance rose, and from which block each range of native attribution reads:
    ``start_blocks`` back from ``latest``, ``finalized_start_blocks`` back from the finalized head. A token invoice's
    deposit is in ``stray_deposit_by_invoice`` too (INC-001)."""

    model_config = ConfigDict(frozen=True)

    invoice_by_deposit: dict[str, str]
    stray_deposit_by_invoice: dict[str, WatchedDeposit]
    start_blocks: list[int]
    finalized_start_blocks: list[int]


class RescanPassPosition(BaseModel):
    """How far a rescan pass has applied: the creation range it is in and the last deposit of it read."""

    model_config = ConfigDict(frozen=True)

    creation_range_index: int = 0
    last_position: DepositCreationPosition | None = None


class RescanPass(BaseModel):
    """One pass of a rescan tier over its deposits: its creation ranges one after another, each in (created_at, id)
    order (2026-10-13). The recent tier's is held in memory only, so a restarted watcher starts it afresh; the old
    tier's is also kept in Redis (``OldRescanTierState``), so a restart resumes it."""

    tier: RescanTier
    # Unix seconds, wall clock: the old tier's pass outlives the process.
    started_at_timestamp: float
    deposits_per_tick: int
    # Each holds the pass's cutoff, fixed when it started.
    creation_ranges: list[DepositCreationRange]
    position: RescanPassPosition = RescanPassPosition()
    deposits_read: int = 0
    deposits_with_money: int = 0
    ticks_taken: int = 0


class OldRescanTierState(BaseModel):
    """The old rescan tier's running pass and when its last pass started, kept in Redis
    (``old_rescan_tier_state_store.py``) after every applied slice, so a deploy resumes the pass instead of rereading
    the oldest deposits first, and the tier's interval holds across restarts (2026-10-13). A copy only: without it the
    next pass starts from the first deposit."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    running_pass: RescanPass | None
    # Unix seconds, wall clock.
    last_pass_started_at_timestamp: float


class WatcherHeartbeat(BaseModel):
    """Written to Redis after every completed tick of one chain (``heartbeat_store.py``); the watcher container's
    healthcheck and ``reconcile`` read it (2026-10-12)."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    # Unix seconds, wall clock: the healthcheck runs in another process.
    completed_at_timestamp: float


class ReconciliationFinding(BaseModel):
    """One thing that needs the operator. ``problem_key`` stays the same while the problem lasts, so it alerts once
    and then only at the reminder cadence (operator_alert_recorder.py); ``alert_kind`` is set on the findings the watcher tells the operator account about
    (``operator.alert``), None on those only ``reconcile`` shows."""

    model_config = ConfigDict(frozen=True)

    problem_key: str
    alert_kind: str | None
    invoice_id: str | None
    # One plain sentence with no address: it is also the alert's text on /activity.
    message: str
    # The row ``reconcile`` prints, in column order.
    columns: dict[str, str]


class ReconciliationCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    check_name: str
    # One line on what was read, printed whether or not anything was found.
    summary: str
    findings: list[ReconciliationFinding]
    # Something the operator should know that needs no action and fails nothing (``reconcile`` prints it as the
    # verdict; the watcher's alerts ignore it): a Monero chain idle because no sidecar is configured.
    warning: str | None = None


class OperatorAlertRecording(BaseModel):
    """What ``OperatorAlertRecorder.record_new_findings`` did: the problems it alerted now, opened or reminded (logged,
    and recorded when the operator account exists); the rest were alerted before and no reminder is due.
    ``operator_account_found`` is None when this process recorded them all lately, so no account was looked up."""

    model_config = ConfigDict(frozen=True)

    alerted_problem_keys: list[str]
    operator_account_found: bool | None


class StaticDepositScanPass(BaseModel):
    """One pass of a static deposit scan tier over its addresses in (created_at, id) order (PLAN.md section 17), held
    in memory: a restarted watcher starts a fresh one."""

    # The hot tier (made or paid since ``hot_since``) or the cold one (every other address); fixed when it starts.
    is_hot_tier: bool
    hot_since: datetime
    # Unix seconds.
    started_at_timestamp: float
    addresses_per_tick: int
    # The last address read; None before the first slice.
    last_scanned: ScannedStaticDeposit | None = None
    addresses_read: int = 0
    addresses_with_new_money: int = 0
    ticks_taken: int = 0


class MoneroScannerAssessment(BaseModel):
    """The scanner sidecar's health for one Monero chain, as ages and lags (``monero_scanner_health.py``)."""

    model_config = ConfigDict(frozen=True)

    seconds_since_tick: float
    maximum_tick_age_seconds: float
    scan_lag_blocks: int | None
    unusable_wallet_count: int
    seconds_confirmed_tip_lagging: float | None


class MoneroScannerUnreadable(LogEvent):
    level = logging.WARNING
    message = "The Monero scanner sidecar did not answer its health read; this tick reads and credits nothing"
    operation = "monero_chain_watcher_tick"
    chain_key: str


class MoneroScannerStalled(LogEvent):
    level = logging.WARNING
    message = (
        "The Monero scanner sidecar answered, but its scan loop has not completed a tick within 3 poll intervals; this"
        " tick reads and credits nothing"
    )
    operation = "monero_chain_watcher_tick"
    chain_key: str
    seconds_since_tick: int


class MoneroScannerBehind(LogEvent):
    level = logging.WARNING
    message = "The Monero scanner sidecar's scan trails its tip; payments in the unscanned blocks are not seen yet"
    operation = "monero_chain_watcher_tick"
    chain_key: str
    scanned_height: int | None
    tip_height: int


class MoneroWalletsUnusable(LogEvent):
    level = logging.ERROR
    message = (
        "The Monero scanner sidecar cannot open or match the view key of watched wallets and holds its scan until they"
        " are fixed (its log names them: monero_wallet_unusable); no invoice of the chain expires and no heartbeat is"
        " written meanwhile"
    )
    operation = "monero_chain_watcher_tick"
    chain_key: str
    unusable_wallet_count: int


class WatcherCatchingUp(LogEvent):
    message = "The watcher is behind the chain; reading more logs before applying balances"
    operation = "chain_watcher_tick"
    chain_key: str
    stream_name: str
    last_block_number: int
    target_block_number: int


class LogRangeNarrowed(LogEvent):
    message = "The endpoint refused an eth_getLogs range; reading half of it while ticks stay on this endpoint"
    operation = "chain_watcher_tick"
    chain_key: str
    stream_name: str
    from_block_number: int
    refused_range_blocks: int
    next_range_blocks: int


class TransferLogsStoppedAtFinalized(LogEvent):
    message = "An eth_getLogs toBlock past the endpoint's head was refused; Transfer reads stop at finalized this tick"
    operation = "chain_watcher_tick"
    chain_key: str
    refused_to_block_number: int
    finalized_block_number: int


class FinalizedHeadWentBack(LogEvent):
    level = logging.WARNING
    message = "The endpoint's finalized block is below the last one applied; tick skipped"
    operation = "chain_watcher_tick"
    chain_key: str
    finalized_block_number: int
    last_applied_block_number: int


class DepositsRescanned(LogEvent):
    message = "Every deposit of a rescan tier rescanned in every asset"
    operation = "chain_watcher_rescan"
    chain_key: str
    # `recent` or `old` (RescanTier).
    rescan_tier: str
    deposit_count: int
    deposits_with_money: int
    tick_count: int
    pass_seconds: float


class RescanSlowerThanInterval(LogEvent):
    level = logging.WARNING
    message = (
        "A rescan tier's pass took longer than its interval; raise RESCAN_MAXIMUM_BALANCE_CALLS_PER_TICK or shorten"
        " recent_deposit_window_seconds"
    )
    operation = "chain_watcher_rescan"
    chain_key: str
    # `recent` or `old` (RescanTier).
    rescan_tier: str
    pass_seconds: float
    # The tier's interval: `rescan_interval_seconds` or `old_deposit_rescan_interval_seconds`.
    tier_interval_seconds: float


class StaticDepositsScanned(LogEvent):
    message = "Every static deposit address of a scan tier scanned in every asset"
    operation = "chain_watcher_static_deposit_scan"
    chain_key: str
    # `hot` or `cold` (PLAN.md section 17).
    scan_tier: str
    address_count: int
    addresses_with_new_money: int
    tick_count: int
    pass_seconds: float


class StaticDepositScanSlowerThanInterval(LogEvent):
    level = logging.WARNING
    message = (
        "A static deposit scan tier's pass took longer than its interval; raise "
        "STATIC_DEPOSIT_MAXIMUM_BALANCE_CALLS_PER_TICK or cap PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT lower"
    )
    operation = "chain_watcher_static_deposit_scan"
    chain_key: str
    # `hot` or `cold`.
    scan_tier: str
    pass_seconds: float
    interval_seconds: float


class StaticDepositAttributionSkipped(LogEvent):
    level = logging.WARNING
    message = "Transfer logs into static deposit addresses unreadable; their money is recorded with no sender"
    operation = "chain_watcher_static_deposit_scan"
    chain_key: str
    from_block_number: int
    to_block_number: int
    error_type: str


class OldRescanTierStateUnavailable(LogEvent):
    level = logging.WARNING
    message = (
        "The old rescan tier's pass could not be read from or written to Redis; it goes on in memory, and a restart"
        " now would start it afresh"
    )
    operation = "chain_watcher_rescan"
    chain_key: str
    # `read` or `write`.
    redis_operation: str


class WatcherHeartbeatNotWritten(LogEvent):
    level = logging.WARNING
    message = "The watcher's heartbeat could not be written to Redis; the container healthcheck will see it stale"
    operation = "chain_watcher_heartbeat"
    chain_key: str


class OperatorAlertRaised(LogEvent):
    level = logging.WARNING
    message = "Operator alert: something needs the operator (kept on the operator account's /activity)"
    operation = "operator_alert"
    # None for an alert about no chain (the host's backups).
    chain_key: str | None
    alert_kind: str
    problem_key: str
    # False when PAY_OPERATOR_ACCOUNT_IDS is empty or its first id names no account: this line is all there is.
    recorded_on_account: bool


class OperatorAlertCheckFailed(LogEvent):
    level = logging.ERROR
    message = "The operator alert checks failed; the next check retries"
    operation = "operator_alert"
    chain_key: str


class OperatorKeyMaintenanceFailed(LogEvent):
    level = logging.ERROR
    message = "The operator key look (leak check, top-ups, returns) failed; the next one retries"
    operation = "operator_key"
    chain_key: str


class WatcherLivenessUnreadable(LogEvent):
    level = logging.WARNING
    message = "The API could not read the watcher's heartbeat from Redis; this liveness check is skipped"
    operation = "watcher_liveness"
    chain_key: str


class IpApiKeyRejectionUnreadable(LogEvent):
    level = logging.WARNING
    message = "The API could not read the ip-api key rejection marker from Redis; this check is skipped"
    operation = "ip_api_key_alert"


class WatcherLockHeldElsewhere(LogEvent):
    level = logging.WARNING
    message = "Another watcher holds the advisory lock; this one idles"
    operation = "chain_watcher_lock"
