"""Finds and fills the nonces a frozen key was given but never used (PLAN.md section 5.1). Once the key signs again,
every later transaction would wait behind such a gap. The owner fills them from the CLI and the runner never does, since
a frozen key may have leaked."""

from collections.abc import Callable

from eth_account.signers.local import LocalAccount
from eth_typing import HexStr
import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.enums import GasEstimateProblem
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.operation_fee_service import OperationFeeService
from app.payments.settlements.operation_gas_service import OperationGasService
from app.payments.settlements.operator_key_service import OperatorKeyService
from app.payments.settlements.repository import SettlementRepository

logger = structlog.get_logger(__name__)

type SessionFactory = Callable[[], AsyncSession]


class AbandonedNonceFill(BaseModel):
    model_config = ConfigDict(frozen=True)

    nonce: int
    transaction_hash: str
    accepting_endpoints: int


class AbandonedNonceService:
    def __init__(
        self, *, chain: EVMChainConfiguration, session_factory: SessionFactory, rpc_client: EVMRPCClient
    ) -> None:
        self.chain = chain
        self.session_factory = session_factory
        self.rpc_client = rpc_client
        self.operation_fee_service = OperationFeeService()
        self.operation_gas_service = OperationGasService()

    async def read_latest_transaction_count(self, operator_address: str) -> int:
        (latest_transaction_count,) = await self.rpc_client.read_highest_transaction_counts(
            [operator_address], block_tag="latest"
        )
        return latest_transaction_count

    async def find_abandoned_nonces(self, operator_address: str) -> list[int]:
        latest_transaction_count = await self.read_latest_transaction_count(operator_address)
        async with self.session_factory() as session:
            return await OperatorKeyService(session).find_abandoned_nonces(
                self.chain.key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
            )

    async def fill_abandoned_nonces(self, account: LocalAccount) -> list[AbandonedNonceFill]:
        """Sends a 0-value transfer to itself at each abandoned nonce and does not wait for it. One that gets lost is
        sent again by the next run."""
        abandoned_nonces = await self.find_abandoned_nonces(account.address)
        if not abandoned_nonces:
            return []

        async def read_fee_inputs(endpoint: EVMRPCEndpoint) -> tuple[int, int, int]:
            block_heads = await endpoint.read_block_heads()
            # The node's estimate, since a rollup's includes the L1 data fee (``OperationGasService``).
            estimated_gas = await endpoint.estimate_gas(
                sender_address=account.address, target_address=account.address, call_data=b"", value=0
            )
            match estimated_gas:
                case GasEstimateProblem():
                    raise httpx.RemoteProtocolError(f"no gas estimate for a transfer to itself: {estimated_gas}")
            return (
                block_heads.latest.base_fee_per_gas,
                await endpoint.read_max_priority_fee_per_gas(),
                self.operation_gas_service.compute_native_transfer_gas_limit(estimated_gas),
            )

        base_fee_per_gas, suggested_priority_fee, gas_limit = await self.rpc_client.call_with_failover(read_fee_inputs)
        fee_cap = ChainFactsService().get_maximum_fee_per_gas_wei(self.chain)
        current_priority_fee = min(
            max(suggested_priority_fee, ChainFactsService().get_minimum_priority_fee_per_gas_wei(self.chain)), fee_cap
        )
        current_max_fee = min(2 * base_fee_per_gas + current_priority_fee, fee_cap)
        fills: list[AbandonedNonceFill] = []
        for nonce in abandoned_nonces:
            async with self.session_factory() as session:
                previous_fees = await SettlementRepository(session=session).read_highest_attempt_fees_at_nonce(
                    self.chain.key, operator_address=account.address, nonce=nonce
                )
            max_fee, priority_fee = current_max_fee, current_priority_fee
            if previous_fees is not None:
                previous_max_fee, previous_priority_fee = previous_fees
                priority_fee = min(
                    self.operation_fee_service.raise_fee(previous_priority_fee, current=current_priority_fee), fee_cap
                )
                max_fee = min(
                    max(self.operation_fee_service.raise_fee(previous_max_fee, current=current_max_fee), priority_fee),
                    fee_cap,
                )
            signed = account.sign_transaction(
                {
                    "type": 2,
                    "chainId": self.chain.chain_id,
                    "nonce": nonce,
                    "to": HexStr(account.address),
                    "value": 0,
                    "gas": gas_limit,
                    "maxFeePerGas": max_fee,
                    "maxPriorityFeePerGas": priority_fee,
                }
            )
            accepting_endpoints = 0
            for endpoint in self.rpc_client.endpoints:
                try:
                    # A node that lags may say the key cannot pay while the others take the transfer.
                    if await endpoint.send_raw_transaction(bytes(signed.raw_transaction)):
                        accepting_endpoints += 1
                except httpx.HTTPError:
                    continue
            fill = AbandonedNonceFill(
                nonce=nonce,
                transaction_hash="0x" + bytes(signed.hash).hex(),
                accepting_endpoints=accepting_endpoints,
            )
            logger.warning(
                "A 0-value transfer of an operator key to itself was offered to every node at a nonce it had abandoned",
                chain_key=self.chain.key,
                operator_address=account.address,
                nonce=nonce,
                transaction_hash=fill.transaction_hash,
                accepting_endpoints=accepting_endpoints,
            )
            fills.append(fill)
        return fills
