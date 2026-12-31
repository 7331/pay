"""The watcher's own read types: what one tick works out before it writes."""

from pydantic import BaseModel, ConfigDict

from app.payments.chain_watcher.enums import RescanTier
from app.payments.chain_watcher.tables import NativeSenderScan
from app.payments.invoices.models import (
    AttributedPayment,
    DepositCreationPosition,
    DepositCreationRange,
)
from app.payments.settlements.models import ReconciliationFinding


class NativeAttribution(BaseModel):
    """Native money into watched deposits found this tick: payments of native invoices, and native stray payments
    into token invoices' deposits (INC-001)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    payments: list[AttributedPayment]
    stray_payments: list[AttributedPayment]
    # Found in blocks an earlier tick left unread: that tick recorded the money with no sender.
    late_stray_payments: list[AttributedPayment]
    # What later ticks read.
    unfinished_ranges: list[NativeSenderScan]
    # False when the node did not serve the blocks, so the next tick should use another one.
    blocks_were_read: bool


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
    (``rescan_service.py``) after every applied slice, so a deploy resumes the pass instead of rereading
    the oldest deposits first, and the tier's interval holds across restarts (2026-10-13). A copy only: without it the
    next pass starts from the first deposit."""

    model_config = ConfigDict(frozen=True)

    running_pass: RescanPass | None
    # Unix seconds, wall clock.
    last_pass_started_at_timestamp: float


class ReconciliationCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    check_name: str
    # One line on what was read, printed whether or not anything was found.
    summary: str
    findings: list[ReconciliationFinding]
    # Something the operator should know that needs no action and fails nothing (``reconcile`` prints it as the
    # verdict; the watcher's alerts ignore it): a Monero chain idle because no sidecar is configured.
    warning: str | None = None
