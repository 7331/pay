"""The watcher's look at a chain's operator keys once a minute: freeze a leaked key, top up a low one, empty a retired
one. Nonces are read from the chain before Postgres, so a nonce the runner just handed out never
looks like a leak. ``reconcile`` runs the same checks and writes nothing."""

from collections import Counter
from datetime import UTC, datetime, timedelta
import time

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.infrastructure.postgres.client import SessionFactory
from app.infrastructure.safe_api.client import SafeAPIClient
from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration
from app.payments.settlements.enums import OperationKind, OperationStatus, OperatorKeyStatus
from app.payments.settlements.models import (
    OperatorKeyFinding,
    OperatorKeyPlan,
    OperatorKeyReadings,
    OperatorKeyReport,
    OperatorKeyRow,
)
from app.payments.settlements.operation_gas_service import OperationGasService
from app.payments.settlements.operator_key_maintenance_decisions import (
    TOP_UP_RETRY_AFTER_FAILURE,
    OperatorKeyMaintenanceDecisions,
)
from app.payments.settlements.operator_key_service import OperatorKeyService
from app.payments.settlements.repository import ACTIVE_STATUSES, SettlementRepository
from app.payments.settlements.tables import OutgoingOperation

logger = structlog.get_logger(__name__)

MAINTENANCE_INTERVAL_SECONDS = 60
TOP_UP_SETTLE_WINDOW = timedelta(minutes=5)


class OperatorKeyMaintenanceService:
    def __init__(
        self,
        *,
        chain: EVMChainConfiguration,
        key_addresses: dict[str, OperatorKeyRole],
        session_factory: SessionFactory,
        rpc_client: EVMRPCClient,
    ) -> None:
        self.chain = chain
        self.key_addresses = key_addresses
        self.session_factory = session_factory
        # Every endpoint of the chain: a new key is adopted at the highest ``latest`` count any of them answers.
        self.rpc_client = rpc_client
        self.last_run_monotonic: float | None = None
        self.multicall3_codec = Multicall3Codec()
        self.safe_api_client = SafeAPIClient()
        self.chain_facts_service = ChainFactsService()
        self.operation_gas_service = OperationGasService()
        self.decisions = OperatorKeyMaintenanceDecisions(
            chain=chain, key_addresses=key_addresses, operation_gas_service=self.operation_gas_service
        )
        # What a look reads each key's balance of: without a treasury only the native coin, the keys' gas.
        self.assets = (
            self.chain_facts_service.list_top_up_assets(chain)
            if self.decisions.has_enabled_treasury
            else [self.decisions.native_asset]
        )

    async def run_when_due(self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads) -> list[OperatorKeyFinding]:
        """At most once per ``MAINTENANCE_INTERVAL_SECONDS``: read, decide, record; the findings to alert."""
        now = time.monotonic()
        if self.last_run_monotonic is not None and now - self.last_run_monotonic < MAINTENANCE_INTERVAL_SECONDS:
            return []
        self.last_run_monotonic = now
        plan = self.decisions.decide(await self.read_readings(endpoint, block_heads=block_heads, record_new_keys=True))
        await self.apply(plan)
        return plan.findings

    # Reads

    async def read_readings(
        self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads, record_new_keys: bool
    ) -> OperatorKeyReadings:
        chain = self.chain
        configured_addresses = list(self.key_addresses)
        # The chain's nonces first, Postgres's after, so a nonce handed out meanwhile is no leak.
        latest_nonces = await endpoint.read_transaction_counts(configured_addresses, block_tag="latest")
        latest_nonce_by_address = dict(zip(configured_addresses, latest_nonces, strict=True))
        now = datetime.now(UTC)
        if record_new_keys:
            latest_nonce_by_address = await self.raise_new_keys_to_highest_latest_nonce(latest_nonce_by_address)
            async with self.session_factory() as session, session.begin():
                await OperatorKeyService(session).ensure_key_states(
                    chain.key, addresses=self.key_addresses, latest_nonce_by_address=latest_nonce_by_address
                )
        async with self.session_factory() as session:
            repository = SettlementRepository(session=session)
            key_states = await repository.list_operator_key_states(chain.key)
            next_nonce_by_address = await repository.read_next_nonces(
                chain.key, operator_addresses=configured_addresses
            )
            active_operation_counts = await repository.count_active_operations_by_operator(chain.key)
            addresses_with_signed_operations = await repository.list_addresses_with_signed_operations(chain.key)
            unmined_native_cost_by_address = await repository.read_unmined_native_costs(chain.key)
            active_key_operations = await repository.list_key_operations(chain.key, statuses=ACTIVE_STATUSES)
            recently_failed_key_operations = await repository.list_key_operations(
                chain.key, statuses=[OperationStatus.FAILED], updated_since=now - TOP_UP_RETRY_AFTER_FAILURE
            )
            recently_final_top_ups = [
                operation
                for operation in await repository.list_key_operations(
                    chain.key, statuses=[OperationStatus.FINAL], updated_since=now - TOP_UP_SETTLE_WINDOW
                )
                if operation.kind == OperationKind.TOP_UP
            ]
            final_native_return_addresses = await repository.list_final_native_treasury_return_addresses(chain.key)
        gas_price = min(
            2 * block_heads.latest.base_fee_per_gas
            + self.chain_facts_service.get_minimum_priority_fee_per_gas_wei(chain),
            self.chain_facts_service.get_maximum_fee_per_gas_wei(chain),
        )
        balances_block_number, balances, treasury_balances, allowances = await self.read_treasury_balances(endpoint)
        native_return_estimated_gas_by_address = await self.operation_gas_service.read_native_return_gas_estimates(
            endpoint,
            chain=chain,
            key_addresses=[
                state.operator_address
                for state in key_states
                if state.status == OperatorKeyStatus.RETIRED
                and state.operator_address not in final_native_return_addresses
                and (balances.get(state.operator_address, {}).get(self.decisions.native_asset.symbol) or 0) > 0
            ],
        )
        return OperatorKeyReadings(
            read_at=now,
            block_timestamp=block_heads.latest.timestamp,
            gas_price=gas_price,
            key_states={state.operator_address: state for state in key_states},
            latest_nonce_by_address=latest_nonce_by_address,
            next_nonce_by_address=next_nonce_by_address,
            active_operation_counts=active_operation_counts,
            addresses_with_signed_operations=addresses_with_signed_operations,
            unmined_native_cost_by_address=unmined_native_cost_by_address,
            active_key_operations=active_key_operations,
            recently_failed_key_operations=recently_failed_key_operations,
            recently_final_top_ups=recently_final_top_ups,
            final_native_return_addresses=final_native_return_addresses,
            native_return_estimated_gas_by_address=native_return_estimated_gas_by_address,
            balances_block_number=balances_block_number,
            balances=balances,
            treasury_balances=treasury_balances,
            allowances=allowances,
        )

    async def raise_new_keys_to_highest_latest_nonce(self, latest_nonce_by_address: dict[str, int]) -> dict[str, int]:
        """A key with no state row yet is adopted at its nonce, once: at the highest ``latest``
        count of every endpoint, since the tick's one may lag and its lower count would later read as a leak."""
        async with self.session_factory() as session:
            recorded_addresses = {
                key_state.operator_address
                for key_state in await SettlementRepository(session=session).list_operator_key_states(self.chain.key)
            }
        if not (new_addresses := [address for address in self.key_addresses if address not in recorded_addresses]):
            return latest_nonce_by_address
        highest_counts = await self.rpc_client.read_highest_transaction_counts(new_addresses, block_tag="latest")
        return latest_nonce_by_address | {
            address: max(count, latest_nonce_by_address.get(address, 0))
            for address, count in zip(new_addresses, highest_counts, strict=True)
        }

    async def read_treasury_balances(
        self, endpoint: EVMRPCEndpoint
    ) -> tuple[
        int | None,
        dict[str, dict[str, int | None]],
        dict[str, int | None],
        dict[str, dict[str, TokenAllowance | None]],
    ]:
        """One aggregate3 at ``latest``: its block number, key balances, the Safe's balances and the keys'
        allowances. Without a treasury only the keys' native balances (their gas)."""
        safe_address = self.chain.treasury.treasury_safe_address
        module_address = self.chain.treasury.allowance_module_address
        calls = [
            self.multicall3_codec.encode_block_number_call(),
            *(
                self.multicall3_codec.encode_balance_call(address, token_address=asset.token_address)
                for address in self.key_addresses
                for asset in self.assets
            ),
        ]
        allowance_keys: list[tuple[str, AssetConfiguration]] = []
        if safe_address is not None and module_address is not None:
            calls += [
                self.multicall3_codec.encode_balance_call(safe_address, token_address=asset.token_address)
                for asset in self.assets
            ]
            # The allowance of each key for each coin its role is topped up in.
            allowance_keys = [
                (address, asset)
                for address, role in self.key_addresses.items()
                for rule in self.chain_facts_service.list_top_up_rules(self.chain, role=role)
                if (asset := self.chain_facts_service.find_asset(self.chain, symbol=rule.asset_symbol)) is not None
            ]
            calls += [
                self.safe_api_client.encode_get_token_allowance_call(
                    allowance_module_address=module_address,
                    safe_address=safe_address,
                    delegate_address=address,
                    token_address=asset.token_address,
                )
                for address, asset in allowance_keys
            ]
        # In the order of the calls.
        results = iter(await endpoint.aggregate3(calls, block_hash=None))
        balances_block_number = self.multicall3_codec.decode_uint256_result(next(results))
        balances = {
            address: {asset.symbol: self.multicall3_codec.decode_uint256_result(next(results)) for asset in self.assets}
            for address in self.key_addresses
        }
        treasury_balances: dict[str, int | None] = {}
        allowances: dict[str, dict[str, TokenAllowance | None]] = {}
        if safe_address is not None and module_address is not None:
            treasury_balances = {
                asset.symbol: self.multicall3_codec.decode_uint256_result(next(results)) for asset in self.assets
            }
            for address, asset in allowance_keys:
                allowances.setdefault(address, {})[asset.symbol] = self.safe_api_client.decode_token_allowance(
                    next(results)
                )
        return balances_block_number, balances, treasury_balances, allowances

    # The report

    async def build_report(self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads) -> OperatorKeyReport:
        """What ``reconcile`` and ``operator list-keys`` print: the same reads and decisions, nothing written."""
        readings = await self.read_readings(endpoint, block_heads=block_heads, record_new_keys=False)
        plan = self.decisions.decide(readings)
        rows = [
            self.build_report_row(address, readings=readings)
            for address in dict.fromkeys([*self.key_addresses, *readings.key_states])
        ]
        return OperatorKeyReport(
            summary=self.build_report_summary(rows, plan=plan),
            rows=rows,
            treasury_balances={
                asset.symbol: self.decisions.format_amount(readings.treasury_balances[asset.symbol], asset=asset)
                for asset in self.assets
                if asset.symbol in readings.treasury_balances
            },
            findings=plan.findings,
        )

    def build_report_row(self, address: str, *, readings: OperatorKeyReadings) -> OperatorKeyRow:
        state = readings.key_states.get(address)
        role = self.key_addresses.get(address) or readings.key_states[address].role
        return OperatorKeyRow(
            key_id=state.id if state is not None else None,
            operator_address=address,
            role=role.value,
            status=state.status.value if state is not None else "not recorded yet",
            reason=state.reason if state is not None else "",
            configured=address in self.key_addresses,
            latest_nonce=readings.latest_nonce_by_address.get(address),
            allocator_next_nonce=readings.next_nonce_by_address.get(address),
            active_operations=readings.active_operation_counts.get(address, 0),
            balances={
                asset.symbol: self.decisions.format_amount(readings.balances[address][asset.symbol], asset=asset)
                for asset in self.assets
                if address in readings.balances
            },
            allowances={
                symbol: self.format_allowance(allowance, asset=asset, block_timestamp=readings.block_timestamp)
                for symbol, allowance in readings.allowances.get(address, {}).items()
                if (asset := self.chain_facts_service.find_asset(self.chain, symbol=symbol)) is not None
            },
        )

    def build_report_summary(self, rows: list[OperatorKeyRow], *, plan: OperatorKeyPlan) -> str:
        treasury_text = (
            f"treasury Safe {self.chain.treasury.treasury_safe_address}"
            if self.decisions.has_enabled_treasury
            else "no treasury Safe (top-ups off)"
        )
        counts = Counter(row.status for row in rows)
        return (
            f"{len(rows)} keys ({', '.join(f'{count} {status}' for status, count in sorted(counts.items()))}); "
            f"{treasury_text}; {len(plan.top_ups)} top-ups and {len(plan.treasury_returns)} returns due"
        )

    def format_allowance(
        self, allowance: TokenAllowance | None, *, asset: AssetConfiguration, block_timestamp: int
    ) -> str:
        if allowance is None:
            return "unreadable"
        available = self.safe_api_client.compute_available_allowance(allowance, block_timestamp=block_timestamp)
        return (
            f"{self.decisions.format_amount(available, asset=asset)} of "
            f"{self.decisions.format_amount(allowance.amount, asset=asset)} left"
        )

    # Writes

    async def apply(self, plan: OperatorKeyPlan) -> None:
        """Freezes, then each new operation in its own savepoint: the unique index on active top-ups turns a
        duplicate into a skipped insert, not a failed look."""
        async with self.session_factory() as session, session.begin():
            key_service = OperatorKeyService(session)
            for address, reason in plan.freezes.items():
                await key_service.freeze_key(
                    self.chain.key, operator_address=address, role=self.key_addresses[address], reason=reason
                )
            for operation in [*plan.top_ups, *plan.treasury_returns]:
                await self.insert_key_operation(session, operation=operation)

    async def insert_key_operation(self, session: AsyncSession, *, operation: OutgoingOperation) -> None:
        try:
            async with session.begin_nested():
                await SettlementRepository(session=session).insert_operation(operation)
        except IntegrityError:
            return
        logger.info(
            "A key operation was recorded (top-up from the treasury, return to it, or the Safe's creation)",
            chain_key=operation.chain_key,
            operation_id=operation.id,
            kind=operation.kind.value,
            operator_address=operation.operator_address,
            recipient_address=operation.recipient_address,
            asset_symbol=operation.asset_symbol,
            amount_base_units=operation.amount_base_units,
        )
