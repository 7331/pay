from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.tables import OutgoingOperation


class OperatorFundsService:
    """Tells whether an operator key can pay for a transaction before it signs one. What its unmined transactions may still
    cost counts as spent, because a node counts it too and the balance does not show it yet."""

    def __init__(self, *, session_factory: Callable[[], AsyncSession]) -> None:
        self.session_factory = session_factory
        self.multicall3_codec = Multicall3Codec()

    async def covers_value_and_gas(
        self,
        operation: OutgoingOperation,
        *,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        value: int,
        gas_cost: int,
    ) -> bool:
        native_balance = await endpoint.read_native_balance(operator_address)
        async with self.session_factory() as session:
            unmined_native_costs = await SettlementRepository(session=session).read_unmined_native_costs(
                operation.chain_key, excluding_operation_id=operation.id
            )
        return native_balance >= value + gas_cost + unmined_native_costs.get(operator_address, 0)

    async def covers_refund(
        self,
        operation: OutgoingOperation,
        *,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        gas_cost: int,
    ) -> bool:
        """The refund's amount and its gas (a token refund's gas from the native coin, its amount from the token)."""
        amount = operation.amount_base_units or 0
        if not await self.covers_value_and_gas(
            operation,
            endpoint=endpoint,
            operator_address=operator_address,
            value=amount if operation.token_address is None else 0,
            gas_cost=gas_cost,
        ):
            return False
        if operation.token_address is None:
            return True
        async with self.session_factory() as session:
            in_flight = await SettlementRepository(session=session).sum_in_flight_refunds(
                operation.chain_key, asset_symbol=operation.asset_symbol or "", excluding_operation_id=operation.id
            )
        (token_balance_result,) = await endpoint.aggregate3(
            [self.multicall3_codec.encode_token_balance_call(operation.token_address, holder_address=operator_address)],
            block_hash=None,
        )
        token_balance = (
            self.multicall3_codec.decode_uint256(token_balance_result.return_data)
            if token_balance_result.succeeded
            else 0
        )
        return token_balance >= amount + in_flight
