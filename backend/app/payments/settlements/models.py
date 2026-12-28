"""What settlements hands to invoices, what a settlement pass and an operator key look read, and what the owner's
commands print."""

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.models import BlockHeads, TransactionReceipt
from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.settlements.enums import (
    OperationKind,
    OperationStatus,
    OperatorKeyStatus,
    TreasurySafeCreationState,
)
from app.payments.settlements.tables import OperatorKeyState, OutgoingOperation


class OperationValue(BaseModel):
    model_config = ConfigDict(frozen=True)

    operation_id: int
    invoice_id: str
    kind: OperationKind
    status: OperationStatus
    transaction_hash: str | None
    recipient_address: str | None
    asset_symbol: str | None
    amount_base_units: int | None
    moved_base_units: int | None
    failure_reason: str | None
    created_at: datetime
    # A sweep's tokens left out by hand (``sweep-invoice --skip-token``); empty for every other operation.
    skipped_token_addresses: tuple[str, ...]


class StaticDepositSweepOutcome(BaseModel):
    """A static deposit sweep that just reached ``final``, ``failed`` or ``needs_owner``; applied
    to its address on the session that wrote that status, before it commits."""

    model_config = ConfigDict(frozen=True)

    operation_id: int
    static_deposit_address_id: str
    status: OperationStatus
    transaction_hash: str | None
    failure_reason: str | None


class SettlementOutcomeApplier(Protocol):
    """Applies an operation that just reached ``final``, ``failed``, ``needs_owner`` or ``waiting_for_float`` to its
    invoice and records its events on the resolving transaction's session. The composition injects it into the
    settlement runner from the domains above this one."""

    async def __call__(self, session: AsyncSession, *, operation: OperationValue) -> None: ...


class StaticDepositSweepOutcomeApplier(Protocol):
    """Applies a static deposit sweep's outcome to its address and records its events on the
    resolving transaction's session. The composition injects it into the settlement runner from the domains above this
    one."""

    async def __call__(self, session: AsyncSession, *, outcome: StaticDepositSweepOutcome) -> None: ...


class UnresolvedStaticDepositSweep(BaseModel):
    """A static deposit sweep still ``pending``, ``broadcast`` or ``mined``, for the stuck-operation alert."""

    model_config = ConfigDict(frozen=True)

    operation_id: int
    static_deposit_address_id: str
    status: OperationStatus
    created_at: datetime


class RefundOfferValue(BaseModel):
    model_config = ConfigDict(frozen=True)

    invoice_id: str
    nonce: str
    sender_address: str
    asset_symbol: str
    amount_base_units: int
    message: str
    expires_at: datetime


class RefundNeedingOwner(BaseModel):
    """A refund the owner may end (``needs_owner``, ``waiting_for_float``) with what the owner looks up on an
    explorer: the nonce and every signed attempt."""

    model_config = ConfigDict(frozen=True)

    operation_id: int
    invoice_id: str
    # needs_owner or waiting_for_float
    status: str
    chain_key: str
    operator_address: str
    nonce: int | None
    recipient_address: str
    asset_symbol: str
    amount_base_units: int
    attempt_transaction_hashes: list[str]
    created_at: datetime


class OperatorKeyFinding(BaseModel):
    """Something about the operator keys or the treasury that needs the operator (the maintenance step and
    ``reconcile``). The message names a key by its ``operator_key_states`` id, role and address."""

    model_config = ConfigDict(frozen=True)

    problem_key: str
    # None: shown by ``reconcile`` only, never alerted.
    alert_kind: str | None
    message: str
    columns: dict[str, str]


class OperatorKeyRow(BaseModel):
    """One key as ``reconcile`` and ``operator list-keys`` show it."""

    model_config = ConfigDict(frozen=True)

    key_id: int | None
    operator_address: str
    role: str
    status: str
    reason: str
    configured: bool
    latest_nonce: int | None
    allocator_next_nonce: int | None
    active_operations: int
    # Asset symbol to a decimal text, "unreadable" when the read failed.
    balances: dict[str, str]
    # Asset symbol to "available / daily amount" of its Allowance Module allowance.
    allowances: dict[str, str]


class OperatorKeyReport(BaseModel):
    """What one look at a chain's operator keys and treasury found (``OperatorKeyMaintenanceService``)."""

    model_config = ConfigDict(frozen=True)

    summary: str
    rows: list[OperatorKeyRow]
    treasury_balances: dict[str, str]
    findings: list[OperatorKeyFinding]


class OperationCount(BaseModel):
    """How many of an invoice's operations of one kind are in one status (reconcile's unapplied-outcome check)."""

    model_config = ConfigDict(frozen=True)

    invoice_id: str
    kind: OperationKind
    status: OperationStatus
    count: int


class TransactionCall(BaseModel):
    """What an operation's transaction does, before gas, fees and nonce."""

    model_config = ConfigDict(frozen=True)

    target_address: str
    call_data: bytes
    # Wei.
    value: int


class SettlementPassReadings(BaseModel):
    """What a pass's steps share, read once before the first step."""

    model_config = ConfigDict(frozen=True)

    block_heads: BlockHeads
    # Every attempt of a ``broadcast`` operation and the transaction of a ``mined`` one whose block is final; None is
    # a transaction this endpoint has not mined (or does not know), as one receipt read says. A hash whose read failed
    # is absent: ``SettlementPassReader.get_receipt`` raises for it, so only its operation's step fails.
    receipts_by_transaction_hash: dict[str, TransactionReceipt | None]
    # Read only for the keys of ``broadcast`` operations with no receipt, one batch; a key whose read failed is absent.
    latest_nonce_by_address: dict[str, int]
    # Read only when a step may sign: a ``pending`` or ``waiting_for_float`` operation, or a possible fee bump. The
    # chain's minimum tip when the node's suggestion could not be read.
    suggested_max_priority_fee_per_gas: int | None
    # The chain's key states (``operator_key_states``); a key with no row yet is active.
    key_status_by_address: dict[str, OperatorKeyStatus]


class OperatorKeyReadings(BaseModel):
    """One look's reads (operator_key_maintenance_service.py)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    read_at: datetime
    block_timestamp: int
    # Wei per gas a top-up is priced at: 2 x base fee + the chain's minimum tip, under the fee cap.
    gas_price: int
    # By address; a key the watcher has not seen yet has none.
    key_states: dict[str, OperatorKeyState]
    latest_nonce_by_address: dict[str, int]
    next_nonce_by_address: dict[str, int]
    active_operation_counts: dict[str, int]
    addresses_with_signed_operations: set[str]
    # What each key's unmined transactions may still take from its native balance.
    unmined_native_cost_by_address: dict[str, int]
    # Top-ups, treasury returns and Safe creations, none of which belongs to an invoice.
    active_key_operations: list[OutgoingOperation]
    recently_failed_key_operations: list[OutgoingOperation]
    recently_final_top_ups: list[OutgoingOperation]
    final_native_return_addresses: set[str]
    # A retired key's ``eth_estimateGas`` of a native transfer to the treasury Safe, read only for one that holds native
    # coin and has no final native return; None when the node cannot estimate it.
    native_return_estimated_gas_by_address: dict[str, int | None]
    # The block the balances were read at (Multicall3 ``getBlockNumber``); None when that call failed.
    balances_block_number: int | None
    # Address, then asset symbol, to base units; None when the read failed. Empty without a treasury.
    balances: dict[str, dict[str, int | None]]
    treasury_balances: dict[str, int | None]
    allowances: dict[str, dict[str, TokenAllowance | None]]


class OperatorKeyPlan(BaseModel):
    """What a look decided. The operations are not in the database yet."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    # Address to why it is frozen.
    freezes: dict[str, str]
    top_ups: list[OutgoingOperation]
    treasury_returns: list[OutgoingOperation]
    findings: list[OperatorKeyFinding]


class TreasurySafeCreation(BaseModel):
    model_config = ConfigDict(frozen=True)

    safe_address: str
    state: TreasurySafeCreationState
    operation_id: int | None


class TreasuryStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    safe_address: str
    owners: list[str] | None
    threshold: int | None
    module_enabled: bool | None
    # Key address to whether the Allowance Module lists it as the Safe's delegate (None: unreadable).
    delegates: dict[str, bool | None]
    pending_setup_calls: list[str]
    key_report: OperatorKeyReport


class SetupExecution(BaseModel):
    model_config = ConfigDict(frozen=True)

    transaction_hash: str | None
    succeeded: bool
    call_count: int


class AbandonedNonceFill(BaseModel):
    model_config = ConfigDict(frozen=True)

    nonce: int
    transaction_hash: str
    accepting_endpoints: int
