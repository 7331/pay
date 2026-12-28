from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import EvmRpcEndpoint
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.tables import OutgoingOperation


class RefundFloatService:
    """Tells whether the operator's float covers a refund (the runner's first attempt and each replacement of it)."""

    def __init__(self, *, session_factory: Callable[[], AsyncSession]) -> None:
        self.session_factory = session_factory
        self.multicall3_codec = Multicall3Codec()

    async def covers_refund(
        self,
        operation: OutgoingOperation,
        *,
        endpoint: EvmRpcEndpoint,
        operator_address: str,
        gas_cost: int,
    ) -> bool:
        """The refund's amount, the other refunds in flight and its gas at ``gas_cost`` (a token refund's gas from the
        native coin, its amount from the token)."""
        async with self.session_factory() as session:
            in_flight = await SettlementRepository(session=session).sum_in_flight_refunds(
                operation.chain_key, asset_symbol=operation.asset_symbol or "", excluding_operation_id=operation.id
            )
        amount = operation.amount_base_units or 0
        native_balance = await endpoint.read_native_balance(operator_address)
        if operation.token_address is None:
            return native_balance >= amount + in_flight + gas_cost
        (token_balance_result,) = await endpoint.aggregate3(
            [self.multicall3_codec.encode_token_balance_call(operation.token_address, holder_address=operator_address)],
            block_hash=None,
        )
        token_balance = (
            self.multicall3_codec.decode_uint256(token_balance_result.return_data)
            if token_balance_result.succeeded
            else 0
        )
        return token_balance >= amount + in_flight and native_balance >= gas_cost
