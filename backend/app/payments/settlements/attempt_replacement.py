"""The gas limit of a replacement attempt (runner_service.py, 2026-10-14).

A replacement at the same nonce prices its fee caps anew, so its gas limit is estimated anew too: on a rollup the
node's estimate includes the parent chain's posting fee as gas, which moves with that chain's fee market
(https://docs.arbitrum.io/how-arbitrum-works/deep-dives/gas-and-fees: "the value returned by ``eth_estimateGas`` will
change over time"), so the first attempt's limit may no longer pay for the transaction at all and no replacement
carrying it would ever mine. The call is the one the caller resolved (a relayed top-up's stored first call, never a
new signature), and nothing about the operation's recipient or amount changes: only the fee caps and the gas limit.
"""

from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import EvmRpcEndpoint
from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader
from app.payments.chains.models import EvmChainConfiguration
from app.payments.settlements.enums import OperationKind, ReplacementRefusal
from app.payments.settlements.operation_gas_service import OperationGasService
from app.payments.settlements.refund_float import RefundFloatService
from app.payments.settlements.tables import OutgoingAttempt, OutgoingOperation


class AttemptReplacementService:
    """Sizes the gas limit of a replacement attempt, or refuses the replacement (module docstring)."""

    def __init__(self, *, session_factory: Callable[[], AsyncSession]) -> None:
        self.operation_gas_service = OperationGasService()
        self.refund_float_service = RefundFloatService(session_factory=session_factory)

    async def estimate_gas_limit(
        self,
        operation: OutgoingOperation,
        *,
        newest_attempt: OutgoingAttempt,
        chain: EvmChainConfiguration,
        endpoint: EvmRpcEndpoint,
        target_address: str,
        call_data: bytes,
        value: int,
        max_fee_per_gas: int,
    ) -> int | ReplacementRefusal:
        """The newest attempt's limit or the fresh estimate's, whichever is higher, once the key (the float, for a
        refund) is known to cover ``value`` and that limit at ``max_fee_per_gas``. A ``ReplacementRefusal`` when the
        call no longer estimates or the balance falls short: nothing is signed then, and the caller rebroadcasts the
        newest attempt, which its own fee caps already fit."""
        try:
            estimated_gas = await endpoint.estimate_gas(
                sender_address=operation.operator_address,
                target_address=target_address,
                call_data=call_data,
                value=value,
            )
        except ConnectionError as error:
            match EvmRpcFailureReader().find_kind(error):
                case EvmRpcFailureKind.EXECUTION_REVERTED:
                    return ReplacementRefusal.ESTIMATE_REVERTS
                case EvmRpcFailureKind.INSUFFICIENT_FUNDS:
                    return ReplacementRefusal.OPERATOR_GAS_SHORT
                case _:
                    raise
        gas_limit = max(
            newest_attempt.gas_limit,
            self.operation_gas_service.compute_gas_limit(
                operation, chain=chain, call_data=call_data, estimated_gas=estimated_gas
            ),
        )
        gas_cost = gas_limit * max_fee_per_gas
        if operation.kind == OperationKind.REFUND:
            funded = await self.refund_float_service.covers_refund(
                operation,
                endpoint=endpoint,
                operator_address=operation.operator_address,
                gas_cost=gas_cost,
            )
        else:
            funded = await self.operation_gas_service.key_covers_value_and_gas(
                endpoint, operator_address=operation.operator_address, value=value, gas_cost=gas_cost
            )
        if not funded:
            return ReplacementRefusal.OPERATOR_GAS_SHORT
        return gas_limit
