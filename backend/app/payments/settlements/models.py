"""What settlements hands to invoices: operations as read types and the outcomes of a watcher pass.

The reads a settlement pass's steps share (``pass_readings.py``).

The operator key look's values (``operator_key_maintenance_service.py``): what one look reads and the plan it
decides.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.infrastructure.evm_rpc_api.models import BlockHeads, TransactionReceipt
from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import AssetConfiguration
from app.payments.settlements.enums import OperationKind, OperationStatus, OperatorKeyStatus
from app.payments.settlements.operator_keys import OperatorKeyStateValue

# A frozen key's unmined sweep, ended so another key sweeps the deposit (runner_service.py): the invoice asks for a
# new sweep instead of blocking (2026-10-13).
OPERATOR_KEY_FROZEN_FAILURE_REASON = "operator_key_frozen"
# A top-up or treasury return its key cannot sign (runner_service.py); the first three are the sending key's fault.
OPERATOR_KEY_UNUSABLE_FAILURE_REASON = "operator_key_unusable"
OPERATOR_KEY_RETIRED_FAILURE_REASON = "operator_key_retired"
OPERATOR_GAS_SHORT_FAILURE_REASON = "operator_gas_short"
TOP_UP_RECIPIENT_UNUSABLE_FAILURE_REASON = "top_up_recipient_unusable"
# A key's own top-up that would wait behind the key's unmined transactions (runner_service.py): nobody's fault, so it
# is not alerted and the next look decides again.
TOP_UP_BEHIND_UNMINED_NONCE_FAILURE_REASON = "top_up_behind_unmined_nonce"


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


class RefundOfferDraft(BaseModel):
    """What the invoices domain asks to offer one sender; settlements writes the text and the nonce."""

    model_config = ConfigDict(frozen=True)

    sender_address: str
    amount_base_units: int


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


# A failed top-up whose sender was at fault (unusable, retired, short of gas, or frozen while it was in flight) backs off that key as a top-up sender
# for ``TOP_UP_RETRY_AFTER_FAILURE``, not the key it fills: another key can send it on the next look (2026-10-14).
SENDER_FAILURE_REASONS = frozenset(
    {
        OPERATOR_KEY_UNUSABLE_FAILURE_REASON,
        OPERATOR_KEY_RETIRED_FAILURE_REASON,
        OPERATOR_GAS_SHORT_FAILURE_REASON,
        OPERATOR_KEY_FROZEN_FAILURE_REASON,
    }
)


class KeyOperationValue(BaseModel):
    model_config = ConfigDict(frozen=True)

    operation_id: int
    kind: OperationKind
    status: OperationStatus
    operator_address: str
    # A top-up's key it fills (operator_key_maintenance_service.py); for the other kinds whoever is paid.
    recipient_address: str | None
    asset_symbol: str | None
    failure_reason: str | None
    block_number: int | None
    created_at: datetime


class OperatorKeyReadings(BaseModel):
    """One look's reads (operator_key_maintenance_service.py)."""

    model_config = ConfigDict(frozen=True)

    block_timestamp: int
    # Wei per gas a top-up is priced at: 2 x base fee + the chain's minimum tip, under the fee cap.
    gas_price: int
    key_states: list[OperatorKeyStateValue]
    latest_nonce_by_address: dict[str, int]
    next_nonce_by_address: dict[str, int]
    active_operation_counts: dict[str, int]
    addresses_with_signed_operations: set[str]
    # What each key's unmined transactions may still take from its native balance.
    unmined_native_cost_by_address: dict[str, int]
    active_key_operations: list[KeyOperationValue]
    stuck_key_operations: list[KeyOperationValue]
    recently_failed_top_ups: list[KeyOperationValue]
    recently_final_top_ups: list[KeyOperationValue]
    recently_failed_treasury_returns: list[KeyOperationValue]
    final_native_return_addresses: set[str]
    # A retired key's ``eth_estimateGas`` of a native transfer to the treasury Safe, read only for one that holds native
    # coin and has no final native return; None when the node refuses to estimate it.
    native_return_estimated_gas_by_address: dict[str, int | None]
    # The block the balances were read at (Multicall3 ``getBlockNumber``); None when that call failed.
    balances_block_number: int | None
    # Address, then asset symbol, to base units; None when the read failed. Empty without a treasury.
    balances: dict[str, dict[str, int | None]]
    treasury_balances: dict[str, int | None]
    allowances: dict[str, dict[str, TokenAllowance | None]]


class TopUpDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The key that sends it: the key it fills, or another that pays its gas (operator_key_maintenance_service.py).
    operator_address: str
    recipient_address: str
    asset: AssetConfiguration
    amount_base_units: int


class TreasuryReturnDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    operator_address: str
    asset: AssetConfiguration
    amount_base_units: int


class KeyFreezeDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    operator_address: str
    role: OperatorKeyRole
    reason: str


class OperatorKeyPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    freezes: list[KeyFreezeDecision]
    top_ups: list[TopUpDecision]
    treasury_returns: list[TreasuryReturnDecision]
    findings: list[OperatorKeyFinding]
