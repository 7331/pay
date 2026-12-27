"""What settlements hands to invoices: operations as read types and the outcomes of a watcher pass.

The operator key look's values (``operator_key_maintenance_service.py``): what one look reads and the plan it
decides.

Typed log records of outgoing transactions. Never a key or a raw transaction; hashes and ids are public.
"""

from datetime import datetime
import logging

from pydantic import BaseModel, ConfigDict

from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.models import AssetConfiguration
from app.payments.settlements.enums import OperationKind, OperationStatus, OperatorKeyRole, OperatorKeyStatus
from app.payments.settlements.operator_keys import OperatorKeyStateValue
from app.shared.logging import LogEvent

# A frozen key's unmined sweep, ended so another key sweeps the deposit (runner_service.py): the invoice asks for a
# new sweep instead of blocking (2026-10-13).
OPERATOR_KEY_FROZEN_FAILURE_REASON = "operator_key_frozen"
# A top-up or treasury return its key cannot sign (runner_service.py); the first three are the sending key's fault.
OPERATOR_KEY_UNUSABLE_FAILURE_REASON = "operator_key_unusable"
OPERATOR_KEY_RETIRED_FAILURE_REASON = "operator_key_retired"
OPERATOR_GAS_SHORT_FAILURE_REASON = "operator_gas_short"
TOP_UP_RECIPIENT_UNUSABLE_FAILURE_REASON = "top_up_recipient_unusable"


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

    @property
    def is_sweep_for_another_key(self) -> bool:
        """A failed sweep that only its frozen key ended: the deposit is swept again by another key, not blocked."""
        return (
            self.kind == OperationKind.SWEEP
            and self.status == OperationStatus.FAILED
            and self.failure_reason == OPERATOR_KEY_FROZEN_FAILURE_REASON
        )


class SettlementOutcome(BaseModel):
    """An operation that just reached ``final``, ``failed``, ``needs_owner`` or ``waiting_for_float``; applied to its
    invoice on the session that wrote that status, before it commits."""

    model_config = ConfigDict(frozen=True)

    operation: OperationValue


class StaticDepositSweepOutcome(BaseModel):
    """A static deposit sweep (PLAN.md section 17) that just reached ``final``, ``failed`` or ``needs_owner``; applied
    to its address on the session that wrote that status, before it commits."""

    model_config = ConfigDict(frozen=True)

    operation_id: int
    static_deposit_address_id: str
    status: OperationStatus
    transaction_hash: str | None
    failure_reason: str | None

    @property
    def is_sweep_for_another_key(self) -> bool:
        """Ended only because its key froze: the address is swept again by another key, not blocked."""
        return self.status == OperationStatus.FAILED and self.failure_reason == OPERATOR_KEY_FROZEN_FAILURE_REASON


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

    @property
    def is_sender_failure(self) -> bool:
        return self.failure_reason in SENDER_FAILURE_REASONS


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

    def key_status_of(self, address: str) -> OperatorKeyStatus:
        """A key with no state row yet is active: it is adopted on sight."""
        state = next((state for state in self.key_states if state.operator_address == address), None)
        return state.status if state is not None else OperatorKeyStatus.ACTIVE

    def is_used_elsewhere(self, address: str) -> bool:
        """Its ``latest`` nonce is past the allocator's. A key with no state row yet (``reconcile`` before the watcher
        saw it) is adopted, not frozen, on sight."""
        latest_nonce = self.latest_nonce_by_address.get(address)
        next_nonce = self.next_nonce_by_address.get(address)
        return (
            any(state.operator_address == address for state in self.key_states)
            and latest_nonce is not None
            and next_nonce is not None
            and latest_nonce > next_nonce
        )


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


class OperationBroadcast(LogEvent):
    message = "Outgoing transaction signed, stored and broadcast"
    operation = "settlement_broadcast"
    operation_id: int
    kind: str
    nonce: int
    transaction_hash: str
    max_fee_per_gas: int
    max_priority_fee_per_gas: int


class OperationFeeBumped(LogEvent):
    message = "Outgoing transaction replaced at the same nonce with higher fees"
    operation = "settlement_fee_bump"
    operation_id: int
    nonce: int
    transaction_hash: str
    max_fee_per_gas: int


class OperationMined(LogEvent):
    message = "Outgoing transaction mined"
    operation = "settlement_mined"
    operation_id: int
    transaction_hash: str
    block_number: int
    succeeded: bool


class OperationResolved(LogEvent):
    message = "Outgoing operation resolved"
    operation = "settlement_resolved"
    operation_id: int
    kind: str
    status: str
    failure_reason: str | None


class OperationWaitingForFloat(LogEvent):
    level = logging.WARNING
    message = "A refund waits: the operator float cannot cover it"
    operation = "settlement_float"
    operation_id: int
    asset_symbol: str


class OperationStepFailed(LogEvent):
    level = logging.ERROR
    message = "One step of an outgoing operation failed; the others went on, it is retried next pass"
    operation = "settlement_step"
    operation_id: int


class ReceiptEndpointSkipped(LogEvent):
    level = logging.WARNING
    message = "An endpoint did not answer a receipt check before a nonce-taken decision; the others decide"
    operation = "settlement_step"
    operation_id: int


class OperatorGasShort(LogEvent):
    level = logging.WARNING
    message = "The operator key cannot pay an operation's gas; it waits for gas"
    operation = "settlement_gas"
    operation_id: int
    chain_key: str
    operator_address: str


class OperationWaitingForUsableKey(LogEvent):
    level = logging.WARNING
    message = "No usable operator key may sign this operation (frozen or retired); it waits"
    operation = "settlement_key"
    operation_id: int
    kind: str
    operator_address: str


class OperationReassignedToKey(LogEvent):
    message = "A pending sweep moved to another sweeper key (its key is frozen, retired or no longer configured)"
    operation = "settlement_key"
    operation_id: int
    previous_operator_address: str
    operator_address: str


class OperatorKeyStatusChanged(LogEvent):
    level = logging.WARNING
    message = "An operator key changed status"
    operation = "operator_key"
    chain_key: str
    key_id: int
    operator_address: str
    previous_status: str
    status: str
    reason: str


class OperatorKeyNonceUsedElsewhere(LogEvent):
    level = logging.ERROR
    message = "An operator key's nonce passed what the allocator handed out: used outside this system, frozen"
    operation = "operator_key"
    chain_key: str
    operator_address: str
    chain_nonce: int
    allocator_next_nonce: int


class KeyOperationRecorded(LogEvent):
    message = "A key operation was recorded (top-up from the treasury, return to it, or the Safe's creation)"
    operation = "operator_key"
    chain_key: str
    operation_id: int
    kind: str
    operator_address: str
    # A top-up's key it fills (the sender's own address, or another key's); a return's or creation's payee.
    recipient_address: str | None
    asset_symbol: str | None
    amount_base_units: int | None


class OperationBroadcastFailed(LogEvent):
    level = logging.WARNING
    message = "Broadcasting a stored attempt failed; it is rebroadcast next pass"
    operation = "settlement_broadcast"
    operation_id: int
    transaction_hash: str


class RefundSettledByOwner(LogEvent):
    level = logging.WARNING
    message = "A needs_owner refund was settled by the owner"
    operation = "settlement_owner"
    operation_id: int
    status: str
    transaction_hash: str | None
    nonce_taken_by_transaction_hash: str | None


class PassBatchReadFailed(LogEvent):
    level = logging.WARNING
    message = "A settlement pass's batched read failed; it reads one request at a time instead"
    operation = "settlement_pass_read"
    # "receipts", "latest_nonces" or "priority_fee"
    read_name: str


class PassSingleReadFailed(LogEvent):
    level = logging.WARNING
    message = "One read of a settlement pass failed; only the operations that need it wait for the next pass"
    operation = "settlement_pass_read"
    read_name: str


class AbandonedNonceFillBroadcast(LogEvent):
    level = logging.WARNING
    message = "A 0-value transfer of an operator key to itself was broadcast at a nonce it had abandoned"
    operation = "operator_key_abandoned_nonce"
    chain_key: str
    operator_address: str
    nonce: int
    transaction_hash: str
    accepting_endpoints: int


class FeeBumpSkippedForRebroadcast(LogEvent):
    level = logging.WARNING
    message = "A fee bump cannot be signed anew; the newest stored attempt is rebroadcast instead"
    operation = "settlement_fee_bump"
    operation_id: int
    reason: str
