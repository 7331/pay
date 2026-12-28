"""The gas of outgoing transactions: their fee caps, their gas limits and whether their key can pay.

A replacement at the same nonce prices its fee caps anew, so its gas limit is estimated anew too: on a rollup the
node's estimate includes the parent chain's posting fee as gas, which moves with that chain's fee market
(https://docs.arbitrum.io/how-arbitrum-works/deep-dives/gas-and-fees: "the value returned by ``eth_estimateGas`` will
change over time"), so the first attempt's limit may no longer pay for the transaction at all and no replacement
carrying it would ever mine."""

import math

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.enums import GasEstimateProblem
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.infrastructure.postgres.client import SessionFactory
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.enums import DEPOSIT_SWEEP_KINDS, OperationKind
from app.payments.settlements.models import TransactionCall
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.tables import OutgoingAttempt, OutgoingOperation

# Replacement caps: geth and bor need at least 10% more on both; 12.5% clears both.
FEE_BUMP_NUMERATOR = 9
FEE_BUMP_DENOMINATOR = 8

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
    def __init__(self, *, session_factory: SessionFactory) -> None:
        self.session_factory = session_factory
        self.chain_facts_service = ChainFactsService()
        self.multicall3_codec = Multicall3Codec()

    # Fee caps

    def raise_fee(self, previous: int, *, current: int) -> int:
        return max(math.ceil(previous * FEE_BUMP_NUMERATOR / FEE_BUMP_DENOMINATOR), current)

    def compute_fee_caps(
        self, chain: EVMChainConfiguration, *, base_fee_per_gas: int, suggested_priority_fee: int
    ) -> tuple[int, int]:
        """(max fee, tip), EIP-1559: the tip is the node's suggestion or the chain's minimum, the max fee twice the base
        fee and the tip, and neither is above the chain's ``maximum_fee_per_gas_gwei``."""
        fee_cap = self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)
        priority_fee = min(
            max(suggested_priority_fee, self.chain_facts_service.get_minimum_priority_fee_per_gas_wei(chain)), fee_cap
        )
        return min(2 * base_fee_per_gas + priority_fee, fee_cap), priority_fee

    def compute_replacement_fee_caps(
        self,
        chain: EVMChainConfiguration,
        *,
        newest_attempt: OutgoingAttempt,
        base_fee_per_gas: int,
        suggested_priority_fee: int,
    ) -> tuple[int, int] | None:
        """(max fee, tip) of a replacement: both raised by the replacement margin over the newest attempt, at least the
        current ones, under the chain's fee cap; None when a full raise no longer fits (the attempt waits for the base
        fee to come down)."""
        fee_cap = self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)
        if self.raise_fee(newest_attempt.max_fee_per_gas, current=0) > fee_cap:
            return None
        current_max_fee, current_priority_fee = self.compute_fee_caps(
            chain, base_fee_per_gas=base_fee_per_gas, suggested_priority_fee=suggested_priority_fee
        )
        priority_fee = min(
            self.raise_fee(newest_attempt.max_priority_fee_per_gas, current=current_priority_fee), fee_cap
        )
        max_fee = min(
            max(
                self.raise_fee(newest_attempt.max_fee_per_gas, current=current_max_fee),
                2 * base_fee_per_gas + priority_fee,
            ),
            fee_cap,
        )
        return max_fee, priority_fee

    # Gas limits

    def add_gas_margin(self, estimated_gas: int) -> int:
        return estimated_gas * GAS_LIMIT_MARGIN_NUMERATOR // GAS_LIMIT_MARGIN_DENOMINATOR + GAS_LIMIT_MARGIN_FLAT

    def compute_native_transfer_gas_limit(self, estimated_gas: int) -> int:
        """21,000 for a plain native transfer, else the node's estimate with a margin. On a rollup the estimate also
        covers posting to the parent chain, so 21,000 would not be enough there."""
        if estimated_gas <= NATIVE_TRANSFER_GAS:
            return NATIVE_TRANSFER_GAS
        return self.add_gas_margin(estimated_gas)

    def compute_treasury_return_gas_reserve(self, chain: EVMChainConfiguration, *, estimated_gas: int | None) -> int:
        """Wei a native treasury return leaves on its key: the headroom times the gas limit its estimate asks for, at the
        chain's fee cap (``TREASURY_RETURN_GAS_RESERVE_HEADROOM``); the fixed fallback gas when there is no estimate."""
        gas = (
            TREASURY_RETURN_FALLBACK_GAS
            if estimated_gas is None
            else TREASURY_RETURN_GAS_RESERVE_HEADROOM * self.compute_native_transfer_gas_limit(estimated_gas)
        )
        return gas * self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)

    async def read_native_return_gas_estimates(
        self, endpoint: EVMRPCEndpoint, *, chain: EVMChainConfiguration, key_addresses: list[str]
    ) -> dict[str, int | None]:
        """Each key's estimated gas for returning its native coin to the treasury Safe, None when the node cannot
        estimate it. We estimate a transfer of nothing, because the real amount is only known once this gas is set
        aside, and the first attempt checks the real one again."""
        if chain.treasury.treasury_safe_address is None:
            return {}
        estimates: dict[str, int | None] = {}
        for key_address in key_addresses:
            estimate = await endpoint.estimate_gas(
                sender_address=key_address,
                target_address=chain.treasury.treasury_safe_address,
                call_data=b"",
                value=0,
            )
            match estimate:
                case GasEstimateProblem():
                    estimates[key_address] = None
                case gas:
                    estimates[key_address] = gas
        return estimates

    def compute_gas_limit(
        self, operation: OutgoingOperation, *, chain: EVMChainConfiguration, call_data: bytes, estimated_gas: int
    ) -> int:
        """``compute_native_transfer_gas_limit`` for a native transfer. A native transfer can cost more than 21,000 (an
        EIP-7702 account or a contract runs code on receipt; 21,000 reverted there, 2026-10-09), and a sweep gets
        headroom for every asset it may move."""
        if call_data == b"":
            return self.compute_native_transfer_gas_limit(estimated_gas)
        gas_limit = self.add_gas_margin(estimated_gas)
        if operation.kind in DEPOSIT_SWEEP_KINDS:
            gas_limit += SWEEP_GAS_HEADROOM_PER_ASSET * (len(self.chain_facts_service.list_token_addresses(chain)) + 1)
        return gas_limit

    async def estimate_replacement_gas_limit(
        self,
        operation: OutgoingOperation,
        *,
        newest_attempt: OutgoingAttempt,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        transaction_call: TransactionCall,
        max_fee_per_gas: int,
    ) -> int | None:
        """The newest attempt's limit or the fresh estimate's, whichever is higher. None when the call no longer
        estimates or the key cannot pay that limit: nothing is signed then, and the caller rebroadcasts the newest
        attempt, which its own fee caps already fit."""
        estimated_gas = await endpoint.estimate_gas(
            sender_address=operator_address,
            target_address=transaction_call.target_address,
            call_data=transaction_call.call_data,
            value=transaction_call.value,
        )
        match estimated_gas:
            case GasEstimateProblem():
                return None
        gas_limit = max(
            newest_attempt.gas_limit,
            self.compute_gas_limit(
                operation, chain=chain, call_data=transaction_call.call_data, estimated_gas=estimated_gas
            ),
        )
        can_pay = await self.can_pay(
            operation,
            endpoint=endpoint,
            operator_address=operator_address,
            value=transaction_call.value,
            gas_cost=gas_limit * max_fee_per_gas,
        )
        return gas_limit if can_pay else None

    # Funds

    async def can_pay(
        self,
        operation: OutgoingOperation,
        *,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        value: int,
        gas_cost: int,
    ) -> bool:
        """Checked before a transaction is signed: one its key cannot pay for never mines and blocks everything the key
        signs after it. What the key's unmined transactions may still cost counts as spent, because a node counts it too
        and the balance does not show it yet. A token refund needs its tokens on the key as well."""
        native_balance = await endpoint.read_native_balance(operator_address)
        async with self.session_factory() as session:
            unmined_native_costs = await SettlementRepository(session=session).read_unmined_native_costs(
                operation.chain_key, excluding_operation_id=operation.id
            )
        if native_balance < value + gas_cost + unmined_native_costs.get(operator_address, 0):
            return False
        if operation.kind != OperationKind.REFUND or operation.token_address is None:
            return True
        if operation.asset_symbol is None or operation.amount_base_units is None:
            raise ValueError(f"refund {operation.id} lacks its asset or amount")
        async with self.session_factory() as session:
            in_flight = await SettlementRepository(session=session).sum_in_flight_refunds(
                operation.chain_key, asset_symbol=operation.asset_symbol, excluding_operation_id=operation.id
            )
        (token_balance_result,) = await endpoint.aggregate3(
            [self.multicall3_codec.encode_token_balance_call(operation.token_address, holder_address=operator_address)],
            block_hash=None,
        )
        token_balance = self.multicall3_codec.decode_uint256_result(token_balance_result)
        return token_balance is not None and token_balance >= operation.amount_base_units + in_flight
