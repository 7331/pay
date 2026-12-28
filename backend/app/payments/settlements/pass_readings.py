"""Reads what a settlement pass's steps share, in one batch each, so the calls do not grow with the number of
operations. A batch that fails is read again one request at a time, so one bad transaction or key never holds up the
others."""

from collections.abc import Awaitable, Callable

import httpx
import structlog

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads, TransactionReceipt
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.enums import OperationStatus, OperatorKeyStatus
from app.payments.settlements.models import SettlementPassReadings
from app.payments.settlements.tables import OutgoingAttempt, OutgoingOperation

logger = structlog.get_logger(__name__)

SIGNING_STATUSES = {OperationStatus.PENDING, OperationStatus.WAITING_FOR_FLOAT}


class SettlementPassReader:
    """Reads what a settlement pass's steps share, and answers from those readings."""

    def waits_for_finality(self, operation: OutgoingOperation, *, finalized_block_number: int) -> bool:
        """A ``mined`` operation whose block is above the finalized head (or that lacks its block or transaction) has no
        step this pass: it needs no read at all."""
        return operation.status == OperationStatus.MINED and (
            operation.block_number is None
            or operation.transaction_hash is None
            or finalized_block_number < operation.block_number
        )

    async def read_pass(
        self,
        operations: list[OutgoingOperation],
        *,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        block_heads: BlockHeads,
        attempts_by_operation_id: dict[int, list[OutgoingAttempt]],
        key_status_by_address: dict[str, OperatorKeyStatus],
    ) -> SettlementPassReadings:
        """In the order a ``broadcast`` step read them before: receipts, then the keys' nonces at ``latest``."""
        transaction_hashes: list[str] = []
        for operation in operations:
            if operation.status == OperationStatus.BROADCAST:
                transaction_hashes.extend(
                    attempt.transaction_hash for attempt in attempts_by_operation_id.get(operation.id, [])
                )
            elif operation.status == OperationStatus.MINED and operation.transaction_hash is not None:
                transaction_hashes.append(operation.transaction_hash)
        receipts_by_transaction_hash: dict[str, TransactionReceipt | None] = await self.read_batch_or_each(
            list(dict.fromkeys(transaction_hashes)), read_name="receipts", read_batch=endpoint.read_transaction_receipts
        )
        # A key is read when every attempt of one of its broadcast operations was read and none has a receipt; one whose
        # receipt read failed has nothing to decide this pass.
        addresses_without_receipt = list(
            dict.fromkeys(
                operation.operator_address
                for operation in operations
                if operation.status == OperationStatus.BROADCAST
                and all(
                    attempt.transaction_hash in receipts_by_transaction_hash
                    and receipts_by_transaction_hash[attempt.transaction_hash] is None
                    for attempt in attempts_by_operation_id.get(operation.id, [])
                )
            )
        )

        async def read_latest_nonces(addresses: list[str]) -> list[int]:
            return await endpoint.read_transaction_counts(addresses, block_tag="latest")

        latest_nonce_by_address = await self.read_batch_or_each(
            addresses_without_receipt, read_name="latest_nonces", read_batch=read_latest_nonces
        )
        suggested_max_priority_fee_per_gas = None
        if addresses_without_receipt or any(operation.status in SIGNING_STATUSES for operation in operations):
            try:
                suggested_max_priority_fee_per_gas = await endpoint.read_max_priority_fee_per_gas()
            except httpx.HTTPError:
                logger.warning(
                    "A settlement pass's batched read failed; it reads one request at a time instead",
                    read_name="priority_fee",
                )
                suggested_max_priority_fee_per_gas = ChainFactsService().get_minimum_priority_fee_per_gas_wei(chain)
        return SettlementPassReadings(
            block_heads=block_heads,
            receipts_by_transaction_hash=receipts_by_transaction_hash,
            latest_nonce_by_address=latest_nonce_by_address,
            suggested_max_priority_fee_per_gas=suggested_max_priority_fee_per_gas,
            key_status_by_address=key_status_by_address,
        )

    async def read_batch_or_each[Value](
        self,
        keys: list[str],
        *,
        read_name: str,
        read_batch: Callable[[list[str]], Awaitable[list[Value]]],
    ) -> dict[str, Value]:
        """``read_batch`` of every key; when the batch fails, each key alone, leaving out those that fail."""
        if not keys:
            return {}
        try:
            return dict(zip(keys, await read_batch(keys), strict=True))
        except httpx.HTTPError:
            logger.warning(
                "A settlement pass's batched read failed; it reads one request at a time instead", read_name=read_name
            )
        values: dict[str, Value] = {}
        for key in keys:
            try:
                (values[key],) = await read_batch([key])
            except httpx.HTTPError:
                logger.warning(
                    "One read of a settlement pass failed; only the operations that need it wait for the next pass",
                    read_name=read_name,
                )
        return values

    def get_key_status(self, readings: SettlementPassReadings, *, address: str) -> OperatorKeyStatus:
        return readings.key_status_by_address.get(address, OperatorKeyStatus.ACTIVE)

    def is_recorded_active_key(self, readings: SettlementPassReadings, *, address: str) -> bool:
        """``active`` with a key state row: a key the watcher has not adopted yet (its first minute's look records
        it, ``operator_key_service.py``) signs nothing, so its nonce row is never taken before it is adopted."""
        return readings.key_status_by_address.get(address) == OperatorKeyStatus.ACTIVE

    def get_receipt(self, readings: SettlementPassReadings, *, transaction_hash: str) -> TransactionReceipt | None:
        """Raises when the node could not read it: the step that needs it fails alone and runs next pass, on another node."""
        if transaction_hash not in readings.receipts_by_transaction_hash:
            raise httpx.TransportError(f"the pass could not read the receipt of {transaction_hash}")
        return readings.receipts_by_transaction_hash[transaction_hash]

    def get_suggested_priority_fee(self, readings: SettlementPassReadings) -> int:
        if readings.suggested_max_priority_fee_per_gas is None:
            raise ValueError("the pass read no priority fee suggestion")
        return readings.suggested_max_priority_fee_per_gas
