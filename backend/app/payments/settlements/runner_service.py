"""Moves every sweep, refund and key operation one step per watcher tick (PLAN.md sections 5 and 5.1). An attempt is
saved before it is sent and an unresolved operation never gets a new nonce, so a crash cannot pay twice. An operation's
end is saved together with its effect on the invoice, always locking the operation before the invoice so the two cannot
deadlock."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from eth_account.signers.local import LocalAccount
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.deposit_factory_api.client import DepositFactoryAPIClient
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.enums import GasEstimateProblem
from app.infrastructure.evm_rpc_api.models import BlockHeads, TransactionReceipt
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.settlements.attempt_replacement import AttemptReplacementService
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.settlements.enums import (
    OperationKind,
    OperationStatus,
    OperatorKeyRole,
    OperatorKeyStatus,
)
from app.payments.settlements.models import (
    OPERATOR_GAS_SHORT_FAILURE_REASON,
    OPERATOR_KEY_FROZEN_FAILURE_REASON,
    TOP_UP_BEHIND_UNMINED_NONCE_FAILURE_REASON,
    SettlementPassReadings,
)
from app.payments.settlements.moved_amount_reader import MovedAmountReader
from app.payments.settlements.operation_attempt_signer import OperationAttemptSigner
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.operation_fee_service import OperationFeeService
from app.payments.settlements.operation_gas_service import NATIVE_TRANSFER_GAS, OperationGasService
from app.payments.settlements.operation_transactions import OperationTransactionBuilder
from app.payments.settlements.operation_value_builder import OperationValueBuilder
from app.payments.settlements.operator_funds_service import OperatorFundsService
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_key_service import OperatorKeyService
from app.payments.settlements.operator_keys import OperatorKeyRing
from app.payments.settlements.pass_readings import SIGNING_STATUSES, SettlementPassReader
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.settlement_outcome_applier import SettlementOutcomeApplier
from app.payments.settlements.static_deposit_sweep_outcome_applier import StaticDepositSweepOutcomeApplier
from app.payments.settlements.tables import OperatorNonce, OutgoingAttempt, OutgoingOperation

logger = structlog.get_logger(__name__)

# No receipt for any attempt while the key's nonce at `latest` moved past ours: something else used the nonce.
NONCE_TAKEN_ELSEWHERE_AFTER = timedelta(minutes=5)

type SessionFactory = Callable[[], AsyncSession]


class SettlementRunner:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        chains_service: ChainsService,
        operator_key_rings: dict[str, OperatorKeyRing],
        factory_clients: dict[str, DepositFactoryAPIClient],
        rpc_clients: dict[str, EVMRPCClient],
        apply_settlement_outcome: SettlementOutcomeApplier,
        apply_static_deposit_sweep_outcome: StaticDepositSweepOutcomeApplier,
    ) -> None:
        self.session_factory = session_factory
        self.apply_settlement_outcome = apply_settlement_outcome
        self.apply_static_deposit_sweep_outcome = apply_static_deposit_sweep_outcome
        self.e2e_failing_resolutions = {
            chain.key: SettlementConfigurationReader().read_e2e_failing_resolutions(chain.key)
            for chain in chains_service.evm_chains
        }
        self.chains_service = chains_service
        self.operator_key_rings = operator_key_rings
        self.transaction_builder = OperationTransactionBuilder(
            factory_clients=factory_clients, operator_key_rings=operator_key_rings
        )
        self.pass_reader = SettlementPassReader()
        self.operation_facts_service = OperationFactsService()
        self.operation_value_builder = OperationValueBuilder()
        self.operation_fee_service = OperationFeeService()
        self.operation_gas_service = OperationGasService()
        self.operation_attempt_signer = OperationAttemptSigner()
        self.moved_amount_reader = MovedAmountReader()
        self.operator_key_facts_service = OperatorKeyFactsService()
        self.operator_funds_service = OperatorFundsService(session_factory=session_factory)
        self.attempt_replacement_service = AttemptReplacementService(session_factory=session_factory)
        # Every endpoint per chain: an unproven end is decided only after each one is asked for the receipts.
        self.rpc_clients = rpc_clients
        # Passes in a row whose step failed, per active operation (in memory: a restart starts the count again). Since
        # an outcome commits with its effect, an effect that keeps failing leaves the operation unresolved and only
        # this count shows it; the watcher's operator alerts read it (2026-10-12).
        self.consecutive_step_failures_by_operation: dict[int, tuple[str, int]] = {}

    async def advance_operations(self, chain_key: str, *, endpoint: EVMRPCEndpoint, block_heads: BlockHeads) -> bool:
        """Moves every active operation of the chain one step. The shared reads come first, and one that fails stops
        only the steps that need it. False when a step failed on the node, so the next tick should use another one."""
        async with self.session_factory() as session:
            repository = SettlementRepository(session=session)
            operations = await repository.list_active_operations(chain_key)
            broadcast_operation_ids = [
                operation.id for operation in operations if operation.status == OperationStatus.BROADCAST
            ]
            attempts = await repository.list_attempts_of_operations(broadcast_operation_ids)
            key_states = await OperatorKeyService(session).list_key_states(chain_key)
        attempts_by_operation_id: dict[int, list[OutgoingAttempt]] = {}
        for attempt in attempts:
            attempts_by_operation_id.setdefault(attempt.operation_id, []).append(attempt)
        chain = self.chains_service.get_evm_chain(chain_key)
        active_operation_ids = {operation.id for operation in operations}
        self.consecutive_step_failures_by_operation = {
            operation_id: failures
            for operation_id, failures in self.consecutive_step_failures_by_operation.items()
            if failures[0] != chain_key or operation_id in active_operation_ids
        }
        operations_to_step: list[OutgoingOperation] = []
        for operation in operations:
            if self.pass_reader.waits_for_finality(operation, finalized_block_number=block_heads.finalized.number):
                self.consecutive_step_failures_by_operation.pop(operation.id, None)
            else:
                operations_to_step.append(operation)
        # Top-ups first: a sweep signed just before a key's own top-up would hold it up.
        operations_to_step.sort(key=lambda operation: operation.kind != OperationKind.TOP_UP)
        readings = await self.pass_reader.read_pass(
            operations_to_step,
            chain=chain,
            endpoint=endpoint,
            block_heads=block_heads,
            attempts_by_operation_id=attempts_by_operation_id,
            key_status_by_address={key_state.operator_address: key_state.status for key_state in key_states},
        )
        node_served_every_step = True
        for pass_operation in operations_to_step:
            operation_id = pass_operation.id
            with structlog.contextvars.bound_contextvars(operation_id=operation_id):
                try:
                    try:
                        await self.advance_operation(
                            pass_operation,
                            chain=chain,
                            endpoint=endpoint,
                            readings=readings,
                            attempts=attempts_by_operation_id.get(operation_id, []),
                        )
                    except httpx.HTTPError:
                        node_served_every_step = False
                        raise
                except Exception:
                    # One operation failing (a node error, a bug, applying its outcome) must not stall the ones
                    # after it (2026-10-09); its transaction rolled back whole, so it is retried next pass.
                    logger.exception(
                        "One step of an outgoing operation failed; the others went on, it is retried next pass",
                        operation_id=operation_id,
                    )
                    _, failures = self.consecutive_step_failures_by_operation.get(operation_id, (chain_key, 0))
                    self.consecutive_step_failures_by_operation[operation_id] = (chain_key, failures + 1)
                    continue
                self.consecutive_step_failures_by_operation.pop(operation_id, None)
        return node_served_every_step

    def find_operations_failing_repeatedly(self, chain_key: str, *, minimum_failures: int) -> dict[int, int]:
        """Operation id to failed passes in a row, for those of the chain at ``minimum_failures`` or more."""
        return {
            operation_id: failures
            for operation_id, (operation_chain_key, failures) in self.consecutive_step_failures_by_operation.items()
            if operation_chain_key == chain_key and failures >= minimum_failures
        }

    async def advance_operation(
        self,
        pass_operation: OutgoingOperation,
        *,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        readings: SettlementPassReadings,
        attempts: list[OutgoingAttempt],
    ) -> None:
        """One step on the operation's row read again. A status changed since the pass's reads (the owner's CLI
        settled it meanwhile) has nothing read for it: the next pass steps it."""
        async with self.session_factory() as session:
            operation = await SettlementRepository(session=session).get_operation(pass_operation.id)
        if operation.status != pass_operation.status:
            return
        match operation.status:
            case OperationStatus.PENDING | OperationStatus.WAITING_FOR_FLOAT:
                await self.send_first_attempt(operation, chain=chain, endpoint=endpoint, readings=readings)
            case OperationStatus.BROADCAST:
                await self.reconcile_broadcast(
                    operation, attempts=attempts, chain=chain, endpoint=endpoint, readings=readings
                )
            case OperationStatus.MINED:
                await self.finalize_mined(operation, readings=readings)
            case OperationStatus.FINAL | OperationStatus.FAILED | OperationStatus.NEEDS_OWNER:
                pass

    async def choose_signing_account(
        self, operation: OutgoingOperation, *, chain: EVMChainConfiguration, readings: SettlementPassReadings
    ) -> LocalAccount | None:
        """The key that signs this unsigned operation; None when it waits or was just failed."""
        ring = self.operator_key_rings[chain.key]

        def usable(address: str) -> bool:
            return ring.find_account(address) is not None and self.pass_reader.is_recorded_active_key(
                readings, address=address
            )

        match operation.kind:
            case OperationKind.SWEEP | OperationKind.STATIC_DEPOSIT_SWEEP:
                sweep_candidates = self.operator_key_facts_service.list_sweep_candidate_addresses(ring.addresses)
                if usable(operation.operator_address) and operation.operator_address in sweep_candidates:
                    return ring.find_account(operation.operator_address)
                async with self.session_factory() as session:
                    counts = await SettlementRepository(session=session).count_active_operations_by_operator(chain.key)
                chosen = self.operator_key_facts_service.choose_sweep_key_address(
                    ring.addresses,
                    unusable_addresses={
                        address
                        for address in self.operator_key_facts_service.list_all_addresses(ring.addresses)
                        if not usable(address)
                    },
                    active_operation_counts=counts,
                )
                if chosen is not None and chosen != operation.operator_address:
                    logger.info(
                        "A pending sweep moved to another sweeper key (its key is frozen, retired or no longer configured)",
                        operation_id=operation.id,
                        previous_operator_address=operation.operator_address,
                        operator_address=chosen,
                    )
                if chosen is not None:
                    return ring.find_account(chosen)
            case OperationKind.REFUND | OperationKind.TREASURY_SAFE_CREATION:
                if usable(ring.addresses.refund_key_address):
                    return ring.refund_account
            case OperationKind.TOP_UP | OperationKind.TREASURY_RETURN:
                failure_reason = self.transaction_builder.find_key_operation_failure_reason(
                    operation, ring=ring, readings=readings
                )
                if failure_reason is not None:
                    await self.resolve(operation, status=OperationStatus.FAILED, failure_reason=failure_reason)
                    return None
                return ring.find_account(operation.operator_address)
        logger.warning(
            "No usable operator key may sign this operation (frozen or retired); it waits",
            operation_id=operation.id,
            kind=operation.kind.value,
            operator_address=operation.operator_address,
        )
        return None

    async def send_first_attempt(
        self,
        operation: OutgoingOperation,
        *,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        readings: SettlementPassReadings,
    ) -> None:
        operator = await self.choose_signing_account(operation, chain=chain, readings=readings)
        if operator is None:
            return
        if await self.is_own_top_up_behind_unmined_nonce(operation, endpoint=endpoint):
            # It would mine only after a transaction that may be stuck, and while it is active no other key can send
            # one. No nonce is spent, and the next look decides again.
            await self.resolve(
                operation, status=OperationStatus.FAILED, failure_reason=TOP_UP_BEHIND_UNMINED_NONCE_FAILURE_REASON
            )
            return
        transaction_call = await self.transaction_builder.transaction_call_of(operation, chain=chain, endpoint=endpoint)
        if transaction_call is None:
            await self.resolve(operation, status=OperationStatus.FAILED, failure_reason="treasury_not_configured")
            return
        target_address, call_data, value = transaction_call
        max_fee_per_gas, max_priority_fee_per_gas = self.operation_fee_service.compute_fee_caps(
            chain, readings=readings
        )
        # Before the estimate: a node estimates a native transfer beyond the balance as an error, not a revert.
        if operation.kind == OperationKind.REFUND and not await self.operator_funds_service.covers_refund(
            operation,
            endpoint=endpoint,
            operator_address=operator.address,
            gas_cost=NATIVE_TRANSFER_GAS * max_fee_per_gas,
        ):
            await self.mark_waiting_for_float(operation)
            return
        estimated_gas = await self.estimate_first_attempt_gas(
            operation,
            endpoint=endpoint,
            operator_address=operator.address,
            target_address=target_address,
            call_data=call_data,
            value=value,
        )
        if estimated_gas is None:
            return
        gas_limit = self.operation_gas_service.compute_gas_limit(
            operation, chain=chain, call_data=call_data, estimated_gas=estimated_gas
        )
        if not await self.key_can_pay_first_attempt(
            operation,
            chain=chain,
            endpoint=endpoint,
            operator_address=operator.address,
            value=value,
            gas_limit=gas_limit,
            max_fee_per_gas=max_fee_per_gas,
        ):
            return
        # Read here, not once a pass: a nonce the key used elsewhere since the pass began must not be taken.
        chain_nonce = await endpoint.read_transaction_count(operator.address, block_tag="pending")
        async with self.session_factory() as session, session.begin():
            repository = SettlementRepository(session=session)
            locked = await repository.get_operation(operation.id, lock=True)
            if locked.status not in SIGNING_STATUSES:
                return
            nonce_row = await repository.lock_operator_nonce(chain.key, operator_address=operator.address)
            if nonce_row is None:
                nonce_row = await repository.insert_operator_nonce(
                    OperatorNonce(chain_key=chain.key, operator_address=operator.address, next_nonce=chain_nonce)
                )
            if chain_nonce > nonce_row.next_nonce and (
                self.pass_reader.get_key_status(readings, address=operator.address) == OperatorKeyStatus.RETIRED
            ):
                # A retired key the owner emptied by hand: adopted, since all it still signs is a return to the Safe.
                nonce_row.next_nonce = chain_nonce
            if chain_nonce > nonce_row.next_nonce:
                # The key signed nonces this allocator never handed out: used outside this system (2026-10-13).
                await self.freeze_key_used_elsewhere(
                    session,
                    chain=chain,
                    operator_address=operator.address,
                    chain_nonce=chain_nonce,
                    allocator_next_nonce=nonce_row.next_nonce,
                )
                return
            nonce = nonce_row.next_nonce
            nonce_row.next_nonce = nonce + 1
            attempt = self.operation_attempt_signer.sign_attempt(
                locked,
                account=operator,
                chain=chain,
                nonce=nonce,
                target_address=target_address,
                call_data=call_data,
                value=value,
                gas_limit=gas_limit,
                max_fee_per_gas=max_fee_per_gas,
                max_priority_fee_per_gas=max_priority_fee_per_gas,
            )
            await repository.insert_attempt(attempt)
            locked.nonce = nonce
            locked.status = OperationStatus.BROADCAST
            locked.operator_address = operator.address
        logger.info(
            "Outgoing transaction signed, stored and broadcast",
            operation_id=operation.id,
            kind=operation.kind.value,
            nonce=nonce,
            transaction_hash=attempt.transaction_hash,
            max_fee_per_gas=max_fee_per_gas,
            max_priority_fee_per_gas=max_priority_fee_per_gas,
        )
        await self.broadcast_attempt(attempt, operation=operation, endpoint=endpoint)

    async def is_own_top_up_behind_unmined_nonce(
        self, operation: OutgoingOperation, *, endpoint: EVMRPCEndpoint
    ) -> bool:
        """The chain first, Postgres after, as the key look reads them."""
        if operation.kind != OperationKind.TOP_UP or operation.recipient_address != operation.operator_address:
            return False
        latest_nonce = await endpoint.read_transaction_count(operation.operator_address, block_tag="latest")
        async with self.session_factory() as session:
            next_nonces = await SettlementRepository(session=session).read_next_nonces(
                operation.chain_key, operator_addresses=[operation.operator_address]
            )
        return next_nonces.get(operation.operator_address, latest_nonce) > latest_nonce

    async def key_can_pay_first_attempt(
        self,
        operation: OutgoingOperation,
        *,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        value: int,
        gas_limit: int,
        max_fee_per_gas: int,
    ) -> bool:
        """Checked before a nonce is taken: a transaction its key cannot pay for never mines and blocks everything the
        key signs after it. When it cannot, the operation waits or has just failed, and this step is over."""
        if operation.kind == OperationKind.REFUND:
            if await self.operator_funds_service.covers_refund(
                operation, endpoint=endpoint, operator_address=operator_address, gas_cost=gas_limit * max_fee_per_gas
            ):
                return True
            await self.mark_waiting_for_float(operation)
            return False
        if operation.kind == OperationKind.TREASURY_RETURN and operation.token_address is None:
            if await self.operator_funds_service.covers_value_and_gas(
                operation,
                endpoint=endpoint,
                operator_address=operator_address,
                value=value,
                gas_cost=gas_limit * ChainFactsService().get_maximum_fee_per_gas_wei(chain),
            ):
                return True
            # The reserve its amount left no longer pays this gas limit at the fee cap (the parent chain's posting fee
            # rose since it was decided): no nonce is spent, and the next look decides the amount anew.
            await self.resolve(
                operation, status=OperationStatus.FAILED, failure_reason="treasury_return_gas_above_reserve"
            )
            return False
        if await self.operator_funds_service.covers_value_and_gas(
            operation,
            endpoint=endpoint,
            operator_address=operator_address,
            value=value,
            gas_cost=gas_limit * max_fee_per_gas,
        ):
            return True
        await self.wait_or_fail_without_gas(operation, operator_address=operator_address)
        return False

    async def wait_or_fail_without_gas(self, operation: OutgoingOperation, *, operator_address: str) -> None:
        """The key cannot pay the operation's gas. A sweep waits, it does not fail: the money is safe in the deposit."""
        if operation.kind == OperationKind.REFUND:
            await self.mark_waiting_for_float(operation)
            return
        if operation.kind in {OperationKind.TOP_UP, OperationKind.TREASURY_RETURN}:
            # The key decides again next minute (and alerts when it cannot pay a top-up's gas).
            await self.resolve(
                operation, status=OperationStatus.FAILED, failure_reason=OPERATOR_GAS_SHORT_FAILURE_REASON
            )
            return
        logger.warning(
            "The operator key cannot pay an operation's gas; it waits for gas",
            operation_id=operation.id,
            chain_key=operation.chain_key,
            operator_address=operator_address,
        )

    async def estimate_first_attempt_gas(
        self,
        operation: OutgoingOperation,
        *,
        endpoint: EVMRPCEndpoint,
        operator_address: str,
        target_address: str,
        call_data: bytes,
        value: int,
    ) -> int | None:
        """The node's estimate. None when the key cannot pay or the call reverts: the operation then waits or has just
        failed, and this step is over."""
        estimate = await endpoint.estimate_gas(
            sender_address=operator_address, target_address=target_address, call_data=call_data, value=value
        )
        match estimate:
            case GasEstimateProblem.INSUFFICIENT_FUNDS:
                await self.wait_or_fail_without_gas(operation, operator_address=operator_address)
                return None
            case GasEstimateProblem.REVERTS:
                if operation.kind == OperationKind.REFUND:
                    # A refund reverts in estimation when the float is short (a token transfer beyond the balance).
                    await self.mark_waiting_for_float(operation)
                    return None
                # A sweep that cannot go through, a top-up beyond the allowance or the Safe's balance: no nonce
                # spent.
                await self.resolve(
                    operation, status=OperationStatus.FAILED, failure_reason=f"{operation.kind.value}_reverts"
                )
                return None
            case gas:
                return gas

    async def freeze_key_used_elsewhere(
        self,
        session: AsyncSession,
        *,
        chain: EVMChainConfiguration,
        operator_address: str,
        chain_nonce: int,
        allocator_next_nonce: int,
    ) -> None:
        logger.error(
            "An operator key's nonce passed what the allocator handed out: used outside this system, frozen",
            chain_key=chain.key,
            operator_address=operator_address,
            chain_nonce=chain_nonce,
            allocator_next_nonce=allocator_next_nonce,
        )
        ring = self.operator_key_rings[chain.key]
        await OperatorKeyService(session).freeze_key(
            chain.key,
            operator_address=operator_address,
            role=self.operator_key_facts_service.find_role(ring.addresses, address=operator_address)
            or OperatorKeyRole.SWEEPER,
            reason=f"used elsewhere: pending nonce {chain_nonce}, allocator next {allocator_next_nonce}",
        )

    async def broadcast_attempt(
        self, attempt: OutgoingAttempt, *, operation: OutgoingOperation, endpoint: EVMRPCEndpoint
    ) -> None:
        """Send a stored attempt, always as a step's last act: when the node fails the step fails with it, and the next
        pass sends the stored attempt again through another node."""
        if not await endpoint.send_raw_transaction(attempt.raw_transaction):
            # The key could pay when it signed, so its balance was spent elsewhere since, or this node is behind; one
            # line a pass, no traceback, until the key has gas (2026-10-09, fork).
            logger.warning(
                "The operator key cannot pay an operation's gas; it waits for gas",
                operation_id=operation.id,
                chain_key=operation.chain_key,
                operator_address=operation.operator_address,
            )
            return
        async with self.session_factory() as session, session.begin():
            stored = await session.get(OutgoingAttempt, attempt.id)
            if stored is not None:
                stored.last_broadcast_at = datetime.now(UTC)

    async def reconcile_broadcast(
        self,
        operation: OutgoingOperation,
        *,
        attempts: list[OutgoingAttempt],
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        readings: SettlementPassReadings,
    ) -> None:
        """``attempts`` are the operation's attempts as the pass read them; only this step adds one, so they are all
        of them, and the pass read every one's receipt."""
        for attempt in attempts:
            receipt = self.pass_reader.get_receipt(readings, transaction_hash=attempt.transaction_hash)
            if receipt is not None:
                await self.record_mined(operation.id, attempt_id=attempt.id, receipt=receipt)
                return
        newest_attempt = attempts[-1]
        latest_nonce = readings.latest_nonce_by_address.get(operation.operator_address)
        if latest_nonce is None:
            raise httpx.TransportError(f"the pass read no nonce of the key of broadcast operation {operation.id}")
        newest_attempt_aged = newest_attempt.created_at < datetime.now(UTC) - NONCE_TAKEN_ELSEWHERE_AFTER
        key_frozen = (
            self.pass_reader.get_key_status(readings, address=operation.operator_address) == OperatorKeyStatus.FROZEN
        )
        if key_frozen and (
            self.operation_facts_service.is_deposit_sweep(operation.kind) or operation.kind == OperationKind.TOP_UP
        ):
            # A sweep is asked for again on another key, whether or not its nonce was used; a top-up its frozen key
            # sends is never sent again (its recipient may be that key), and another key may send it next look.
            if newest_attempt_aged:
                await self.resolve_without_receipt(
                    operation, attempts=attempts, chain=chain, failure_reason=OPERATOR_KEY_FROZEN_FAILURE_REASON
                )
                return
            if operation.kind == OperationKind.TOP_UP:
                return
        if operation.nonce is not None and latest_nonce > operation.nonce:
            # Our nonce is used: one of our attempts mined (this endpoint may not serve its receipt yet) or another
            # transaction took it. A bump or a rebroadcast cannot help, so the newest attempt only ages from here.
            if newest_attempt_aged:
                await self.resolve_without_receipt(
                    operation, attempts=attempts, chain=chain, failure_reason="nonce_taken_elsewhere"
                )
            return
        if (
            newest_attempt.created_at < datetime.now(UTC) - timedelta(seconds=chain.fee_bump_after_seconds)
            and not key_frozen
        ):
            await self.replace_with_higher_fees(
                operation, newest_attempt=newest_attempt, chain=chain, endpoint=endpoint, readings=readings
            )
            return
        # A frozen key's stored attempts are only rebroadcast: it signs nothing new.
        await self.broadcast_attempt(newest_attempt, operation=operation, endpoint=endpoint)

    async def resolve_without_receipt(
        self,
        operation: OutgoingOperation,
        *,
        attempts: list[OutgoingAttempt],
        chain: EVMChainConfiguration,
        failure_reason: str,
    ) -> None:
        """Asks every node for a receipt before giving up on an operation, since one that is behind may just not have
        it. A node that does not answer is skipped, but two must have said no (one on a chain with a single node). If
        that was wrong, the owner settles the refund with ``mark-paid``."""
        chain_endpoints = self.rpc_clients[chain.key].endpoints
        endpoints_without_receipt = 0
        for chain_endpoint in chain_endpoints:
            try:
                endpoint_receipts = await chain_endpoint.read_transaction_receipts(
                    [attempt.transaction_hash for attempt in attempts]
                )
            except httpx.HTTPError:
                logger.warning(
                    "An endpoint did not answer a receipt check before a nonce-taken decision; the others decide",
                    operation_id=operation.id,
                )
                continue
            for attempt, receipt in zip(attempts, endpoint_receipts, strict=True):
                if receipt is not None:
                    await self.record_mined(operation.id, attempt_id=attempt.id, receipt=receipt)
                    return
            endpoints_without_receipt += 1
        if endpoints_without_receipt < min(2, len(chain_endpoints)):
            return
        # A refund's failure is not proven, so it keeps its reservation and waits for the owner (no double refund).
        # A sweep may simply fail (another sweep moves the money to the same destination); so may a key operation:
        # what it moved, if anything, shows in the key's balances, which the next decision reads.
        status = OperationStatus.NEEDS_OWNER if operation.kind == OperationKind.REFUND else OperationStatus.FAILED
        await self.resolve(operation, status=status, failure_reason=failure_reason)

    async def replace_with_higher_fees(
        self,
        operation: OutgoingOperation,
        *,
        newest_attempt: OutgoingAttempt,
        chain: EVMChainConfiguration,
        endpoint: EVMRPCEndpoint,
        readings: SettlementPassReadings,
    ) -> None:
        if operation.nonce is None:
            return
        account = self.operator_key_rings[chain.key].find_account(operation.operator_address)
        if account is None:
            await self.rebroadcast_instead_of_bump(
                newest_attempt, operation=operation, endpoint=endpoint, reason="operator_key_not_configured"
            )
            return
        replacement_fee_caps = self.operation_fee_service.compute_replacement_fee_caps(
            chain, newest_attempt=newest_attempt, readings=readings
        )
        if replacement_fee_caps is None:
            await self.broadcast_attempt(newest_attempt, operation=operation, endpoint=endpoint)
            return
        max_fee, priority_fee = replacement_fee_caps
        # A top-up sent for another key resends its first call, never a new signature (operation_transactions.py).
        transaction_call = (
            self.operation_attempt_signer.read_stored_call(newest_attempt)
            if operation.kind == OperationKind.TOP_UP and operation.recipient_address != operation.operator_address
            else await self.transaction_builder.transaction_call_of(operation, chain=chain, endpoint=endpoint)
        )
        if transaction_call is None:
            await self.rebroadcast_instead_of_bump(
                newest_attempt, operation=operation, endpoint=endpoint, reason="treasury_not_configured"
            )
            return
        target_address, call_data, value = transaction_call
        gas_limit = await self.attempt_replacement_service.estimate_gas_limit(
            operation,
            newest_attempt=newest_attempt,
            chain=chain,
            endpoint=endpoint,
            target_address=target_address,
            call_data=call_data,
            value=value,
            max_fee_per_gas=max_fee,
        )
        if gas_limit is None:
            # Read after the estimate: a call that now reverts is likely the first attempt mined since the pass's reads.
            latest_nonce = await endpoint.read_transaction_count(operation.operator_address, block_tag="latest")
            if latest_nonce <= operation.nonce:
                await self.rebroadcast_instead_of_bump(
                    newest_attempt, operation=operation, endpoint=endpoint, reason="reverts_or_gas_short"
                )
            return
        # The pass's ``latest`` nonce is older than this step: a replacement at a nonce used since cannot mine.
        if await endpoint.read_transaction_count(operation.operator_address, block_tag="latest") > operation.nonce:
            return
        attempt = self.operation_attempt_signer.sign_attempt(
            operation,
            account=account,
            chain=chain,
            nonce=operation.nonce,
            target_address=target_address,
            call_data=call_data,
            value=value,
            gas_limit=gas_limit,
            max_fee_per_gas=max_fee,
            max_priority_fee_per_gas=priority_fee,
        )
        async with self.session_factory() as session, session.begin():
            await SettlementRepository(session=session).insert_attempt(attempt)
        logger.info(
            "Outgoing transaction replaced at the same nonce with higher fees",
            operation_id=operation.id,
            nonce=operation.nonce,
            transaction_hash=attempt.transaction_hash,
            max_fee_per_gas=max_fee,
        )
        await self.broadcast_attempt(attempt, operation=operation, endpoint=endpoint)

    async def rebroadcast_instead_of_bump(
        self, newest_attempt: OutgoingAttempt, *, operation: OutgoingOperation, endpoint: EVMRPCEndpoint, reason: str
    ) -> None:
        logger.warning(
            "A fee bump cannot be signed anew; the newest stored attempt is rebroadcast instead",
            operation_id=operation.id,
            reason=reason,
        )
        await self.broadcast_attempt(newest_attempt, operation=operation, endpoint=endpoint)

    async def record_mined(self, operation_id: int, *, attempt_id: int, receipt: TransactionReceipt) -> None:
        async with self.session_factory() as session, session.begin():
            repository = SettlementRepository(session=session)
            operation = await repository.get_operation(operation_id, lock=True)
            attempt = await session.get(OutgoingAttempt, attempt_id)
            if attempt is not None:
                attempt.receipt_succeeded = receipt.succeeded
                attempt.receipt_block_number = receipt.block_number
                attempt.receipt_block_hash = receipt.block_hash
                attempt.receipt_gas_used = receipt.gas_used
                attempt.receipt_effective_gas_price = receipt.effective_gas_price
            operation.status = OperationStatus.MINED
            operation.transaction_hash = receipt.transaction_hash
            operation.block_number = receipt.block_number
            operation.block_hash = receipt.block_hash
        logger.info(
            "Outgoing transaction mined",
            operation_id=operation_id,
            transaction_hash=receipt.transaction_hash,
            block_number=receipt.block_number,
            succeeded=receipt.succeeded,
        )

    async def finalize_mined(self, operation: OutgoingOperation, *, readings: SettlementPassReadings) -> None:
        if operation.block_number is None or operation.transaction_hash is None:
            return
        if readings.block_heads.finalized.number < operation.block_number:
            return
        receipt = self.pass_reader.get_receipt(readings, transaction_hash=operation.transaction_hash)
        if receipt is None:
            # Reorged out before finality: back to reconciling every attempt.
            await self.set_status(operation.id, status=OperationStatus.BROADCAST)
            return
        if receipt.block_hash != operation.block_hash:
            async with self.session_factory() as session, session.begin():
                locked = await SettlementRepository(session=session).get_operation(operation.id, lock=True)
                locked.block_number = receipt.block_number
                locked.block_hash = receipt.block_hash
            return
        if not receipt.succeeded:
            await self.resolve(
                operation, status=OperationStatus.FAILED, failure_reason=f"{operation.kind.value}_reverted"
            )
            return
        # A refund, top-up or treasury return moved what its receipt's Transfer logs to the recipient say (a native
        # one its value); a sweep's moves are its DepositSwept events, a Safe creation moves nothing.
        moved = (
            self.moved_amount_reader.read_moved_by_own_transaction(operation, receipt=receipt)
            if operation.kind in {OperationKind.REFUND, OperationKind.TOP_UP, OperationKind.TREASURY_RETURN}
            else None
        )
        await self.resolve(operation, status=OperationStatus.FINAL, moved_base_units=moved)

    async def set_status(self, operation_id: int, *, status: OperationStatus) -> None:
        async with self.session_factory() as session, session.begin():
            operation = await SettlementRepository(session=session).get_operation(operation_id, lock=True)
            operation.status = status

    async def mark_waiting_for_float(self, operation: OutgoingOperation) -> None:
        """``waiting_for_float``; an outcome only on the transition, so the owner is told once."""
        if operation.status == OperationStatus.WAITING_FOR_FLOAT:
            return
        logger.warning(
            "A refund waits: the operator float cannot cover it",
            operation_id=operation.id,
            asset_symbol=operation.asset_symbol or "",
        )
        await self.resolve(operation, status=OperationStatus.WAITING_FOR_FLOAT)

    async def resolve(
        self,
        operation: OutgoingOperation,
        *,
        status: OperationStatus,
        failure_reason: str | None = None,
        moved_base_units: int | None = None,
    ) -> None:
        """The new status and its effect on its invoice or static address in one transaction;
        nothing when the locked row left the status this step read (the owner's CLI settled it meanwhile)."""
        async with self.session_factory() as session, session.begin():
            locked = await SettlementRepository(session=session).get_operation(operation.id, lock=True)
            if locked.status != operation.status:
                return
            if failure_reason == OPERATOR_KEY_FROZEN_FAILURE_REASON and not await OperatorKeyService(
                session
            ).lock_if_frozen(locked.chain_key, operator_address=locked.operator_address):
                # Unfrozen or retired since the pass began: the key signs again, so its nonce must not be given up.
                return
            locked.status = status
            locked.failure_reason = failure_reason
            if moved_base_units is not None:
                locked.moved_base_units = moved_base_units
            await session.flush()
            if self.operation_facts_service.has_invoice(locked.kind):
                if (locked.kind.value, status.value) in self.e2e_failing_resolutions[locked.chain_key]:
                    # Only the fork e2e sets this hook (configuration.py).
                    raise RuntimeError(
                        f"PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE: {locked.kind.value} {operation.id} -> {status.value}"
                    )
                await self.apply_settlement_outcome(
                    session, operation=self.operation_value_builder.build_operation_value(locked)
                )
            elif (
                static_deposit_outcome := self.operation_value_builder.build_static_deposit_sweep_outcome(
                    locked, status=status
                )
            ) is not None:
                await self.apply_static_deposit_sweep_outcome(session, outcome=static_deposit_outcome)
            kind = locked.kind
        logger.info(
            "Outgoing operation resolved",
            operation_id=operation.id,
            kind=kind.value,
            status=status.value,
            failure_reason=failure_reason,
        )
