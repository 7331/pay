from app.infrastructure.evm_rpc_api.endpoint import EvmRpcEndpoint
from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EvmChainConfiguration
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.tables import OutgoingOperation

GAS_LIMIT_MARGIN_NUMERATOR = 5
GAS_LIMIT_MARGIN_DENOMINATOR = 4
GAS_LIMIT_MARGIN_FLAT = 10_000
NATIVE_TRANSFER_GAS = 21_000
# A sweep lists the tokens the deposit holds when its attempt is signed; native dust landing between the estimate
# and the send (anyone can front-run), or a replacement that lists a token received since, adds a transfer the
# estimate did not see. About 30k each measured on a fork (2026-10-09). Headroom for every configured asset, so any
# replacement fits the first attempt's limit; unused gas is not charged.
SWEEP_GAS_HEADROOM_PER_ASSET = 40_000
# A native return to the Safe runs the proxy's receive (an event, about 30k gas in all). Its amount leaves behind
# this many times the gas limit its estimate asks for, at the fee cap (2026-10-14), so a rollup's parent-chain posting
# fee can rise between the look, the first signing and every replacement without a replacement outgrowing the balance.
TREASURY_RETURN_GAS_RESERVE_HEADROOM = 2
# The reserve's gas when the node will not estimate the return (the first attempt then fails at its own estimate).
TREASURY_RETURN_FALLBACK_GAS = 60_000


class OperationGasService:
    """Sizes an outgoing transaction's gas limit from the node's estimate and the gas reserve a native treasury return
    leaves on its key."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.operation_facts_service = OperationFactsService()

    def compute_native_transfer_gas_limit(self, estimated_gas: int) -> int:
        """21,000 for a native transfer to a plain account; else the estimate with a margin. On a rollup the node's
        estimate of a plain transfer is above 21,000, since it includes the L1 data fee as gas (24,296 on Arbitrum One,
        2026-10-14), and a limit of 21,000 would not pay it; the estimate is always asked for, never assumed."""
        if estimated_gas <= NATIVE_TRANSFER_GAS:
            return NATIVE_TRANSFER_GAS
        return estimated_gas * GAS_LIMIT_MARGIN_NUMERATOR // GAS_LIMIT_MARGIN_DENOMINATOR + GAS_LIMIT_MARGIN_FLAT

    def compute_treasury_return_gas_reserve(self, chain: EvmChainConfiguration, *, estimated_gas: int | None) -> int:
        """Wei a native treasury return leaves on its key: the headroom times the gas limit its estimate asks for, at the
        chain's fee cap (``TREASURY_RETURN_GAS_RESERVE_HEADROOM``); the fixed fallback gas when there is no estimate."""
        gas = (
            TREASURY_RETURN_FALLBACK_GAS
            if estimated_gas is None
            else TREASURY_RETURN_GAS_RESERVE_HEADROOM * self.compute_native_transfer_gas_limit(estimated_gas)
        )
        return gas * self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)

    async def read_native_return_gas_estimates(
        self, endpoint: EvmRpcEndpoint, *, chain: EvmChainConfiguration, key_addresses: list[str]
    ) -> dict[str, int | None]:
        """``eth_estimateGas`` of a native transfer from each key to the treasury Safe, as a retired key's return would
        send it. The amount is not known yet (it is what is left after the reserve this estimate sizes), so the estimate
        is of a transfer of nothing, which no balance can refuse; the first attempt estimates the real amount again and
        checks the balance against it (runner_service.py). None when the node says it reverts or the key cannot pay."""
        if chain.treasury.treasury_safe_address is None:
            return {}
        estimates: dict[str, int | None] = {}
        for key_address in key_addresses:
            try:
                estimates[key_address] = await endpoint.estimate_gas(
                    sender_address=key_address,
                    target_address=chain.treasury.treasury_safe_address,
                    call_data=b"",
                    value=0,
                )
            except ConnectionError as error:
                match EvmRpcFailureReader().find_kind(error):
                    case EvmRpcFailureKind.EXECUTION_REVERTED | EvmRpcFailureKind.INSUFFICIENT_FUNDS:
                        estimates[key_address] = None
                    case _:
                        raise
        return estimates

    async def key_covers_value_and_gas(
        self, endpoint: EvmRpcEndpoint, *, operator_address: str, value: int, gas_cost: int
    ) -> bool:
        """The key's native balance at ``latest`` pays ``value`` and ``gas_cost``, as a node checks a transaction."""
        return await endpoint.read_native_balance(operator_address) >= value + gas_cost

    def compute_gas_limit(
        self, operation: OutgoingOperation, *, chain: EvmChainConfiguration, call_data: bytes, estimated_gas: int
    ) -> int:
        """``compute_native_transfer_gas_limit`` for a native transfer. A native transfer can cost more than 21,000 (an
        EIP-7702 account or a contract runs code on receipt; 21,000 reverted there, 2026-10-09), and a sweep gets
        headroom for every asset it may move."""
        if call_data == b"":
            return self.compute_native_transfer_gas_limit(estimated_gas)
        gas_limit = estimated_gas * GAS_LIMIT_MARGIN_NUMERATOR // GAS_LIMIT_MARGIN_DENOMINATOR + GAS_LIMIT_MARGIN_FLAT
        if self.operation_facts_service.is_deposit_sweep(operation.kind):
            gas_limit += SWEEP_GAS_HEADROOM_PER_ASSET * (len(self.chain_facts_service.list_token_addresses(chain)) + 1)
        return gas_limit
