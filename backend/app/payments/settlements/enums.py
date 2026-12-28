"""The closed sets of the settlements domain."""

from enum import StrEnum


class OperationKind(StrEnum):
    SWEEP = "sweep"
    REFUND = "refund"
    # An operator key pulls funds to itself from the treasury Safe through its Allowance Module allowance.
    TOP_UP = "top_up"
    # A retired key sends what it holds back to the treasury Safe (and only there).
    TREASURY_RETURN = "treasury_return"
    # The refund key deploys the treasury Safe (``treasury create-safe``).
    TREASURY_SAFE_CREATION = "treasury_safe_creation"
    # The factory's ``sweepToDestination`` for a static deposit address: no invoice, its address
    # in ``static_deposit_address_id``.
    STATIC_DEPOSIT_SWEEP = "static_deposit_sweep"


# The operator keys' own operations: no invoice, no static deposit address, no effect elsewhere.
KEY_OPERATION_KINDS = frozenset(
    {OperationKind.TOP_UP, OperationKind.TREASURY_RETURN, OperationKind.TREASURY_SAFE_CREATION}
)
# The factory's ``sweepToDestination``, for an invoice's deposit or a static deposit address.
DEPOSIT_SWEEP_KINDS = frozenset({OperationKind.SWEEP, OperationKind.STATIC_DEPOSIT_SWEEP})


class OperationStatus(StrEnum):
    PENDING = "pending"
    WAITING_FOR_FLOAT = "waiting_for_float"
    BROADCAST = "broadcast"
    MINED = "mined"
    FINAL = "final"
    FAILED = "failed"
    # An unproven end (our nonce mined, no receipt of ours found on any endpoint): never retried, a refund keeps
    # its amount reserved until the owner settles it by hand.
    NEEDS_OWNER = "needs_owner"


# Not yet resolved: the operation may still move money.
ACTIVE_STATUSES = frozenset(
    {OperationStatus.PENDING, OperationStatus.WAITING_FOR_FLOAT, OperationStatus.BROADCAST, OperationStatus.MINED}
)
# Not signed yet: its first attempt may still be signed.
SIGNING_STATUSES = frozenset({OperationStatus.PENDING, OperationStatus.WAITING_FOR_FLOAT})
# Signed: its nonce is taken, and it may still mine or be reorged out.
SIGNED_STATUSES = frozenset({OperationStatus.BROADCAST, OperationStatus.MINED})
# Active, without a refund that waits for float on purpose.
UNRESOLVED_SENDING_STATUSES = frozenset({OperationStatus.PENDING, OperationStatus.BROADCAST, OperationStatus.MINED})
# The refunds the owner may end by hand: an unproven end, and one waiting for float that may never be sendable (a
# blacklisted token recipient, a reverting account; no nonce is used yet, 2026-10-09).
OWNER_SETTLEABLE_REFUND_STATUSES = frozenset({OperationStatus.NEEDS_OWNER, OperationStatus.WAITING_FOR_FLOAT})


class OperatorKeyStatus(StrEnum):
    ACTIVE = "active"
    # Used outside this system (its nonce passed what the allocator handed out): never signs or gets work again
    # until the owner's ``operator unfreeze-key``.
    FROZEN = "frozen"
    # The owner's ``operator retire-key``: no new work; what it holds goes back to the treasury Safe.
    RETIRED = "retired"


class OperationFailureReason(StrEnum):
    """Why an operation failed (``outgoing_operations.failure_reason``), beside ``<kind>_reverts`` when its first
    estimate reverts and ``<kind>_reverted`` when the transaction did."""

    # A frozen key's unmined sweep or top-up, ended so another key sends it: the invoice asks for a new sweep instead of
    # blocking (2026-10-13).
    OPERATOR_KEY_FROZEN = "operator_key_frozen"
    # A top-up or treasury return its key cannot sign.
    OPERATOR_KEY_UNUSABLE = "operator_key_unusable"
    OPERATOR_KEY_RETIRED = "operator_key_retired"
    OPERATOR_GAS_SHORT = "operator_gas_short"
    TOP_UP_RECIPIENT_UNUSABLE = "top_up_recipient_unusable"
    # A key's own top-up that would wait behind the key's unmined transactions: nobody's fault, so it is not alerted and
    # the next look decides again.
    TOP_UP_BEHIND_UNMINED_NONCE = "top_up_behind_unmined_nonce"
    # The reserve a native return left no longer pays its gas.
    TREASURY_RETURN_GAS_ABOVE_RESERVE = "treasury_return_gas_above_reserve"
    TREASURY_NOT_CONFIGURED = "treasury_not_configured"
    # Our nonce is used and no node has a receipt of ours.
    NONCE_TAKEN_ELSEWHERE = "nonce_taken_elsewhere"
    # The owner's ``mark-unpaid``.
    OWNER_MARKED_UNPAID = "owner_marked_unpaid"


# A failed top-up whose sender was at fault backs off that key as a sender for ``TOP_UP_RETRY_AFTER_FAILURE``, not the
# key it fills: another key can send it on the next look (2026-10-14).
SENDER_FAILURE_REASONS = frozenset(
    {
        OperationFailureReason.OPERATOR_KEY_UNUSABLE,
        OperationFailureReason.OPERATOR_KEY_RETIRED,
        OperationFailureReason.OPERATOR_GAS_SHORT,
        OperationFailureReason.OPERATOR_KEY_FROZEN,
    }
)


class TreasurySafeCreationState(StrEnum):
    # There is code at the address already.
    DEPLOYED = "deployed"
    # A new operation creates it.
    RECORDED = "recorded"
    # An operation recorded before is still active.
    UNDER_WAY = "under_way"


class SettlementErrorCode(StrEnum):
    """Why a request about a refund offer fails: the answer's ``detail``."""

    REFUND_OFFER_NOT_FOUND = "refund_offer_not_found"
    REFUND_OFFER_USED = "refund_offer_used"
    REFUND_SIGNATURE_INVALID = "refund_signature_invalid"
