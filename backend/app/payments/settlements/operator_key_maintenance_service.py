"""The watcher's look at a chain's operator keys once a minute: freeze a leaked key, top up a low one, empty a retired
one. Nonces are read from the chain before Postgres, so a nonce the runner just handed out never
looks like a leak. ``reconcile`` runs the same checks and writes nothing."""

from datetime import UTC, datetime, timedelta
import time

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads, Multicall3Result
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.infrastructure.postgres.client import SessionFactory
from app.infrastructure.safe_api.client import SafeAPIClient
from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration
from app.payments.settlements.enums import OperationKind, OperationStatus, OperatorKeyStatus
from app.payments.settlements.models import (
    TOP_UP_BEHIND_UNMINED_NONCE_FAILURE_REASON,
    KeyFreezeDecision,
    KeyOperationValue,
    OperatorKeyFinding,
    OperatorKeyPlan,
    OperatorKeyReadings,
    OperatorKeyReport,
    TopUpDecision,
    TreasuryReturnDecision,
)
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.operation_gas_service import OperationGasService
from app.payments.settlements.operation_value_builder import OperationValueBuilder
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_key_maintenance_decisions import OperatorKeyMaintenanceDecisions
from app.payments.settlements.operator_key_report_builder import OperatorKeyReportBuilder
from app.payments.settlements.operator_key_service import OperatorKeyService
from app.payments.settlements.operator_keys import OperatorKeyAddresses
from app.payments.settlements.repository import ACTIVE_STATUSES, SettlementRepository
from app.payments.settlements.tables import OutgoingOperation
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

logger = structlog.get_logger(__name__)

MAINTENANCE_INTERVAL_SECONDS = 60
# executeAllowanceTransfer of a token through a Safe module: about 90k gas; headroom for a cold Safe.
TOP_UP_GAS_ESTIMATE = 150_000
KEY_OPERATION_STUCK_AGE = timedelta(minutes=30)
TOP_UP_RETRY_AFTER_FAILURE = timedelta(minutes=30)
TOP_UP_SETTLE_WINDOW = timedelta(minutes=5)


class OperatorKeyMaintenanceService:
    def __init__(
        self,
        *,
        chain: EVMChainConfiguration,
        key_addresses: OperatorKeyAddresses,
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
        self.report_builder = OperatorKeyReportBuilder(chain=chain, key_addresses=key_addresses)
        self.decisions = OperatorKeyMaintenanceDecisions()
        self.operation_facts_service = OperationFactsService()
        self.operation_gas_service = OperationGasService()
        self.operation_value_builder = OperationValueBuilder()
        self.operator_key_facts_service = OperatorKeyFactsService()

    async def run_when_due(self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads) -> list[OperatorKeyFinding]:
        """At most once per ``MAINTENANCE_INTERVAL_SECONDS``: read, decide, record; the findings to alert."""
        now = time.monotonic()
        if self.last_run_monotonic is not None and now - self.last_run_monotonic < MAINTENANCE_INTERVAL_SECONDS:
            return []
        self.last_run_monotonic = now
        readings = await self.read_readings(endpoint, block_heads=block_heads, record_new_keys=True)
        plan = self.decide(readings)
        await self.apply(plan)
        return plan.findings

    async def build_report(self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads) -> OperatorKeyReport:
        """``reconcile``: the same reads and decisions, nothing written."""
        readings = await self.read_readings(endpoint, block_heads=block_heads, record_new_keys=False)
        return self.report_builder.build_report(readings, plan=self.decide(readings))

    # Reads

    def decode_uint256_result_or_none(self, result: Multicall3Result) -> int | None:
        """A uint256 an aggregate3 call returned; None when that call failed."""
        return self.multicall3_codec.decode_uint256(result.return_data) if result.succeeded else None

    async def read_readings(
        self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads, record_new_keys: bool
    ) -> OperatorKeyReadings:
        chain = self.chain
        configured_addresses = self.operator_key_facts_service.list_all_addresses(self.key_addresses)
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
            key_states = await OperatorKeyService(session).list_key_states(chain.key)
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
        fee_cap = ChainFactsService().get_maximum_fee_per_gas_wei(chain)
        gas_price = min(
            2 * block_heads.latest.base_fee_per_gas + ChainFactsService().get_minimum_priority_fee_per_gas_wei(chain),
            fee_cap,
        )
        balances_block_number, balances, treasury_balances, allowances = await self.read_treasury_balances(endpoint)
        native_symbol = ChainFactsService().get_native_asset(chain).symbol
        native_return_estimated_gas_by_address = await self.operation_gas_service.read_native_return_gas_estimates(
            endpoint,
            chain=chain,
            key_addresses=[
                state.operator_address
                for state in key_states
                if state.status == OperatorKeyStatus.RETIRED
                and state.operator_address not in final_native_return_addresses
                and (balances.get(state.operator_address, {}).get(native_symbol) or 0) > 0
            ],
        )
        return OperatorKeyReadings(
            block_timestamp=block_heads.latest.timestamp,
            gas_price=gas_price,
            key_states=key_states,
            latest_nonce_by_address=latest_nonce_by_address,
            next_nonce_by_address=next_nonce_by_address,
            active_operation_counts=active_operation_counts,
            addresses_with_signed_operations=addresses_with_signed_operations,
            unmined_native_cost_by_address=unmined_native_cost_by_address,
            active_key_operations=[
                self.operation_value_builder.build_key_operation_value(operation) for operation in active_key_operations
            ],
            stuck_key_operations=[
                self.operation_value_builder.build_key_operation_value(operation)
                for operation in active_key_operations
                if operation.created_at < now - KEY_OPERATION_STUCK_AGE
            ],
            recently_failed_top_ups=[
                self.operation_value_builder.build_key_operation_value(operation)
                for operation in recently_failed_key_operations
                if operation.kind == OperationKind.TOP_UP
                and operation.failure_reason != TOP_UP_BEHIND_UNMINED_NONCE_FAILURE_REASON
            ],
            recently_final_top_ups=[
                self.operation_value_builder.build_key_operation_value(operation)
                for operation in recently_final_top_ups
            ],
            recently_failed_treasury_returns=[
                self.operation_value_builder.build_key_operation_value(operation)
                for operation in recently_failed_key_operations
                if operation.kind == OperationKind.TREASURY_RETURN
            ],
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
        new_addresses = [
            address
            for address in self.operator_key_facts_service.list_all_addresses(self.key_addresses)
            if address not in recorded_addresses
        ]
        if not new_addresses:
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
        chain = self.chain
        treasury = chain.treasury
        addresses = self.operator_key_facts_service.list_all_addresses(self.key_addresses)
        assets = (
            ChainFactsService().list_top_up_assets(chain)
            if ChainFactsService().has_enabled_treasury(chain)
            else [ChainFactsService().get_native_asset(chain)]
        )
        calls = [
            self.multicall3_codec.encode_block_number_call(),
            *(
                self.multicall3_codec.encode_balance_call(address, token_address=asset.token_address)
                for address in addresses
                for asset in assets
            ),
        ]
        allowance_keys: list[tuple[str, AssetConfiguration]] = []
        safe_address = treasury.treasury_safe_address
        module_address = treasury.allowance_module_address
        if safe_address is not None and module_address is not None:
            calls += [
                self.multicall3_codec.encode_balance_call(safe_address, token_address=asset.token_address)
                for asset in assets
            ]
            allowance_keys = self.list_top_up_allowance_keys()
            calls += [
                self.safe_api_client.encode_get_token_allowance_call(
                    allowance_module_address=module_address,
                    safe_address=safe_address,
                    delegate_address=address,
                    token_address=asset.token_address,
                )
                for address, asset in allowance_keys
            ]
        results = await endpoint.aggregate3(calls, block_hash=None)
        balances_block_number = self.decode_uint256_result_or_none(results[0])
        balances: dict[str, dict[str, int | None]] = {}
        position = 1
        for address in addresses:
            for asset in assets:
                balances.setdefault(address, {})[asset.symbol] = self.decode_uint256_result_or_none(results[position])
                position += 1
        treasury_balances: dict[str, int | None] = {}
        allowances: dict[str, dict[str, TokenAllowance | None]] = {}
        if safe_address is not None and module_address is not None:
            for asset in assets:
                treasury_balances[asset.symbol] = self.decode_uint256_result_or_none(results[position])
                position += 1
            for address, asset in allowance_keys:
                allowances.setdefault(address, {})[asset.symbol] = self.safe_api_client.decode_token_allowance(
                    results[position]
                )
                position += 1
        return balances_block_number, balances, treasury_balances, allowances

    def list_top_up_allowance_keys(self) -> list[tuple[str, AssetConfiguration]]:
        """Each configured key and each asset of its role's top-up rules: the allowances the look reads."""
        chain = self.chain
        allowance_keys: list[tuple[str, AssetConfiguration]] = []
        for address in self.operator_key_facts_service.list_all_addresses(self.key_addresses):
            role = self.operator_key_facts_service.find_role(self.key_addresses, address=address)
            for rule in ChainFactsService().list_top_up_rules(chain, role=role or OperatorKeyRole.SWEEPER):
                asset = ChainFactsService().find_asset(chain, symbol=rule.asset_symbol)
                if asset is not None:
                    allowance_keys.append((address, asset))
        return allowance_keys

    # Decisions: reads in, a plan out, nothing written

    def label_of(self, address: str, *, readings: OperatorKeyReadings) -> str:
        """How alerts name a key: its row id, role and address, so the operator can send to it."""
        state = next((state for state in readings.key_states if state.operator_address == address), None)
        role = self.operator_key_facts_service.find_role(self.key_addresses, address=address) or (
            state.role if state is not None else None
        )
        role_text = role.value if role is not None else "unconfigured"
        return (
            f"Operator key {state.key_id} ({role_text}, {address})"
            if state is not None
            else f"A new {role_text} key ({address})"
        )

    def decide(self, readings: OperatorKeyReadings) -> OperatorKeyPlan:
        chain = self.chain
        state_by_address = {state.operator_address: state for state in readings.key_states}
        freezes: list[KeyFreezeDecision] = []
        top_ups: list[TopUpDecision] = []
        treasury_returns: list[TreasuryReturnDecision] = []
        findings: list[OperatorKeyFinding] = []
        # Keys that may send a top-up this look, for themselves or for a key with no gas, and the
        # native coin each has left once the top-ups already decided this look paid their gas.
        sending_addresses = self.decisions.list_top_up_sending_addresses(self.key_addresses, readings=readings)
        remaining_native_by_address = self.decisions.read_remaining_native_by_sending_address(
            chain, readings=readings, sending_addresses=sending_addresses
        )
        # What the Safe has left once the top-ups already decided this look took their amount.
        remaining_treasury_balances = {symbol: held or 0 for symbol, held in readings.treasury_balances.items()}
        for address in self.operator_key_facts_service.list_all_addresses(self.key_addresses):
            state = state_by_address.get(address)
            status = self.operator_key_facts_service.get_key_status(readings, address=address)
            role = (
                self.operator_key_facts_service.find_role(self.key_addresses, address=address)
                or OperatorKeyRole.SWEEPER
            )
            label = self.label_of(address, readings=readings)
            if status == OperatorKeyStatus.RETIRED:
                # Never frozen: its owner may empty it by hand; only its returns to the Safe still sign (runner).
                if ChainFactsService().has_enabled_treasury(chain):
                    treasury_returns.extend(self.decide_treasury_returns(address, readings=readings))
                continue
            latest_nonce = readings.latest_nonce_by_address.get(address)
            next_nonce = readings.next_nonce_by_address.get(address)
            used_elsewhere = self.operator_key_facts_service.is_used_elsewhere(readings, address=address)
            if status == OperatorKeyStatus.FROZEN or used_elsewhere:
                if status != OperatorKeyStatus.FROZEN:
                    freezes.append(
                        KeyFreezeDecision(
                            operator_address=address,
                            role=role,
                            reason=f"used elsewhere: latest nonce {latest_nonce}, allocator next {next_nonce}",
                        )
                    )
                findings.append(
                    self.decisions.build_key_used_elsewhere_finding(
                        chain,
                        address=address,
                        state=state,
                        label=label,
                        remove_delegate_instruction=self.remove_delegate_instruction(),
                    )
                )
                continue
            if ChainFactsService().has_enabled_treasury(chain) and status == OperatorKeyStatus.ACTIVE:
                self.decide_top_ups(
                    address,
                    role=role,
                    label=label,
                    readings=readings,
                    sending_addresses=sending_addresses,
                    remaining_native_by_address=remaining_native_by_address,
                    remaining_treasury_balances=remaining_treasury_balances,
                    top_ups=top_ups,
                    findings=findings,
                )
        findings.extend(self.find_treasury_low(readings))
        findings.extend(self.find_key_operation_problems(readings))
        return OperatorKeyPlan(freezes=freezes, top_ups=top_ups, treasury_returns=treasury_returns, findings=findings)

    def remove_delegate_instruction(self) -> str:
        """The freeze alert's first ask; nothing without a treasury Safe."""
        chain = self.chain
        if not ChainFactsService().has_enabled_treasury(chain):
            return ""
        return (
            "Its treasury allowance still lets it pull up to a day's allowance from the Safe to any address: remove "
            f"its delegate NOW: `docker exec pay-7331-watcher python -m app.cli treasury setup-transactions --chain "
            f"{chain.key} > removal.json` lists `removeDelegate` for it; load that file in the Safe app's Transaction "
            "Builder and sign it. "
        )

    def decide_top_ups(
        self,
        address: str,
        *,
        role: OperatorKeyRole,
        label: str,
        readings: OperatorKeyReadings,
        sending_addresses: list[str],
        remaining_native_by_address: dict[str, int],
        remaining_treasury_balances: dict[str, int],
        top_ups: list[TopUpDecision],
        findings: list[OperatorKeyFinding],
    ) -> None:
        chain = self.chain
        balances = readings.balances.get(address, {})
        busy_symbols = self.decisions.find_busy_top_up_asset_symbols(address, readings=readings)
        for rule in ChainFactsService().list_top_up_rules(chain, role=role):
            asset = ChainFactsService().find_asset(chain, symbol=rule.asset_symbol)
            balance = balances.get(rule.asset_symbol)
            if (
                asset is None
                or balance is None
                or balance >= AssetFactsService().convert_to_base_units(asset, amount=rule.low_amount)
            ):
                continue
            if rule.asset_symbol in busy_symbols:
                continue
            key_state = next((state for state in readings.key_states if state.operator_address == address), None)
            key_reference = key_state.key_id if key_state is not None else "new"
            problem_suffix = f"{chain.key}:{key_reference}:{asset.symbol}"
            balance_text = (
                f"{DecimalAmountFormatter().format_base_units(balance, decimals=asset.decimals)} {asset.symbol}"
            )
            gas_cost = TOP_UP_GAS_ESTIMATE * readings.gas_price
            sender_address = self.decisions.choose_top_up_sender_address(
                address,
                gas_cost=gas_cost,
                readings=readings,
                sending_addresses=sending_addresses,
                remaining_native_by_address=remaining_native_by_address,
            )
            if sender_address is None and self.decisions.can_top_itself_up_later(
                chain, address=address, gas_cost=gas_cost, readings=readings, sending_addresses=sending_addresses
            ):
                continue
            if sender_address is None:
                findings.append(
                    self.decisions.build_top_up_gas_short_finding(
                        chain,
                        label=label,
                        rule=rule,
                        asset=asset,
                        balance_text=balance_text,
                        problem_suffix=problem_suffix,
                    )
                )
                continue
            allowance = readings.allowances.get(address, {}).get(asset.symbol)
            available = (
                self.safe_api_client.compute_available_allowance(allowance, block_timestamp=readings.block_timestamp)
                if allowance
                else 0
            )
            if available <= 0:
                findings.append(
                    self.decisions.build_allowance_exhausted_finding(
                        chain,
                        label=label,
                        rule=rule,
                        asset=asset,
                        allowance=allowance,
                        balance_text=balance_text,
                        problem_suffix=problem_suffix,
                    )
                )
                continue
            amount = min(
                AssetFactsService().convert_to_base_units(asset, amount=rule.target_amount) - balance,
                available,
                remaining_treasury_balances.get(asset.symbol, 0),
            )
            # An empty Safe is ``treasury_low``'s alert.
            if amount <= 0:
                continue
            remaining_native_by_address[sender_address] -= gas_cost
            remaining_treasury_balances[asset.symbol] -= amount
            top_ups.append(
                TopUpDecision(
                    operator_address=sender_address, recipient_address=address, asset=asset, amount_base_units=amount
                )
            )

    def decide_treasury_returns(self, address: str, *, readings: OperatorKeyReadings) -> list[TreasuryReturnDecision]:
        """A retired key whose signed transactions are all final, with no return under way and no top-up another key
        still sends it: its tokens first, then its native coin once (a top-up landing after that would stay on the key).
        Work it never signed does not hold this up, since a retired key signs nothing more."""
        chain = self.chain
        if address in readings.addresses_with_signed_operations or any(
            (operation.kind == OperationKind.TREASURY_RETURN and operation.operator_address == address)
            or (operation.kind == OperationKind.TOP_UP and operation.recipient_address == address)
            for operation in readings.active_key_operations
        ):
            return []
        backing_off_symbols = {
            operation.asset_symbol
            for operation in readings.recently_failed_treasury_returns
            if operation.operator_address == address
        }
        if backing_off_symbols:
            # One failed: the next try waits, tokens and native coin alike (the native return comes last anyway).
            return []
        balances = readings.balances.get(address, {})
        returns = [
            TreasuryReturnDecision(operator_address=address, asset=asset, amount_base_units=balance)
            for asset in ChainFactsService().list_top_up_assets(chain)
            if asset.token_address is not None and (balance := balances.get(asset.symbol))
        ]
        if returns or any(
            balances.get(asset.symbol) is None for asset in ChainFactsService().list_top_up_assets(chain)
        ):
            return returns
        if address in readings.final_native_return_addresses:
            return []
        native_balance = balances.get(ChainFactsService().get_native_asset(chain).symbol) or 0
        reserve = self.operation_gas_service.compute_treasury_return_gas_reserve(
            chain, estimated_gas=readings.native_return_estimated_gas_by_address.get(address)
        )
        if native_balance <= reserve:
            return []
        return [
            TreasuryReturnDecision(
                operator_address=address,
                asset=ChainFactsService().get_native_asset(chain),
                amount_base_units=native_balance - reserve,
            )
        ]

    def find_treasury_low(self, readings: OperatorKeyReadings) -> list[OperatorKeyFinding]:
        chain = self.chain
        if not ChainFactsService().has_enabled_treasury(chain):
            return []
        active_addresses = [
            address
            for address in self.operator_key_facts_service.list_all_addresses(self.key_addresses)
            if all(
                state.status == OperatorKeyStatus.ACTIVE
                for state in readings.key_states
                if state.operator_address == address
            )
        ]
        findings: list[OperatorKeyFinding] = []
        for asset in ChainFactsService().list_top_up_assets(chain):
            needed = sum(
                AssetFactsService().convert_to_base_units(asset, amount=rule.daily_allowance_amount)
                for address in active_addresses
                for rule in ChainFactsService().list_top_up_rules(
                    chain,
                    role=(
                        self.operator_key_facts_service.find_role(self.key_addresses, address=address)
                        or OperatorKeyRole.SWEEPER
                    ),
                )
                if rule.asset_symbol == asset.symbol
            )
            held = readings.treasury_balances.get(asset.symbol)
            if needed == 0 or (held is not None and held >= needed):
                continue
            held_text = (
                "unreadable"
                if held is None
                else DecimalAmountFormatter().format_base_units(held, decimals=asset.decimals)
            )
            held_reading_text = (
                "an unreadable amount of"
                if held is None
                else DecimalAmountFormatter().format_base_units_for_reading(held, decimals=asset.decimals)
            )
            needed_text = DecimalAmountFormatter().format_base_units(needed, decimals=asset.decimals)
            findings.append(
                OperatorKeyFinding(
                    problem_key=f"treasury_low:{chain.key}:{asset.symbol}",
                    alert_kind="treasury_low",
                    message=f"The {chain.name} treasury Safe {chain.treasury.treasury_safe_address}, which tops up pay-7331's "
                    "operator keys, holds "
                    f"{held_reading_text} {asset.symbol}, less than one day of the keys' allowances ({needed_text} "
                    f"{asset.symbol}): once it is empty the keys stop being topped up. Send {asset.symbol} on "
                    f"{chain.name} to the Safe.",
                    columns={"key": "treasury Safe", "asset": asset.symbol, "holds": held_text, "problem": "low"},
                )
            )
        return findings

    def keys_text_of(self, operation: KeyOperationValue, *, readings: OperatorKeyReadings) -> str:
        """The key an operation is for, and for a top-up another key sends, that sender."""
        operator_label = self.label_of(operation.operator_address, readings=readings).lower()
        if operation.kind != OperationKind.TOP_UP or operation.recipient_address in {None, operation.operator_address}:
            return operator_label
        return (
            f"{self.label_of(operation.recipient_address or '', readings=readings).lower()}, sent by {operator_label}"
        )

    def find_key_operation_problems(self, readings: OperatorKeyReadings) -> list[OperatorKeyFinding]:
        chain = self.chain
        retry_minutes = int(TOP_UP_RETRY_AFTER_FAILURE.total_seconds() // 60)
        findings = [
            OperatorKeyFinding(
                problem_key=f"operation_stuck:{operation.operation_id}",
                alert_kind="operation_stuck",
                message=f"{operation.kind.value.capitalize()} {operation.operation_id} of "
                f"{self.keys_text_of(operation, readings=readings)} on {chain.name} is still "
                f"{operation.status.value} after {int(KEY_OPERATION_STUCK_AGE.total_seconds() // 60)} minutes.",
                columns={
                    "key": str(operation.operation_id),
                    "asset": operation.asset_symbol or "",
                    "holds": "",
                    "problem": f"{operation.kind.value} {operation.status.value}",
                },
            )
            for operation in readings.stuck_key_operations
        ]
        findings.extend(
            OperatorKeyFinding(
                problem_key=f"top_up_failed:{operation.operation_id}",
                alert_kind="top_up_failed",
                message=f"A {operation.asset_symbol} top-up of {self.keys_text_of(operation, readings=readings)} on "
                f"{chain.name} failed ({operation.failure_reason}); "
                + (
                    f"its sender sends no top-up for {retry_minutes} minutes, another key may send it now. "
                    "Check that key's gas and status with `operator list-keys`."
                    if self.operation_facts_service.is_sender_failure(operation)
                    else f"the next try waits {retry_minutes} minutes. Check the treasury setup with `treasury status`."
                ),
                columns={
                    "key": str(operation.operation_id),
                    "asset": operation.asset_symbol or "",
                    "holds": "",
                    "problem": f"top_up failed: {operation.failure_reason}",
                },
            )
            for operation in readings.recently_failed_top_ups
        )
        findings.extend(
            OperatorKeyFinding(
                problem_key=f"treasury_return_failed:{chain.key}:"
                f"{self.key_reference_of(operation.operator_address, readings=readings)}:{operation.asset_symbol}",
                alert_kind="treasury_return_failed",
                message=f"A {operation.asset_symbol} treasury return of "
                f"{self.label_of(operation.operator_address, readings=readings).lower()} on {chain.name} failed "
                f"({operation.failure_reason}); the next try waits "
                f"{int(TOP_UP_RETRY_AFTER_FAILURE.total_seconds() // 60)} minutes. Check the key's gas and the "
                "treasury Safe with `operator list-keys`, or move what it holds by hand.",
                columns={
                    "key": str(operation.operation_id),
                    "asset": operation.asset_symbol or "",
                    "holds": "",
                    "problem": f"treasury_return failed: {operation.failure_reason}",
                },
            )
            for operation in readings.recently_failed_treasury_returns
        )
        return findings

    def key_reference_of(self, address: str, *, readings: OperatorKeyReadings) -> str:
        state = next((state for state in readings.key_states if state.operator_address == address), None)
        return str(state.key_id) if state is not None else "new"

    # Writes

    async def apply(self, plan: OperatorKeyPlan) -> None:
        """Freezes, then each new operation in its own savepoint: the unique index on active top-ups turns a
        duplicate into a skipped insert, not a failed look."""
        chain = self.chain
        async with self.session_factory() as session, session.begin():
            key_service = OperatorKeyService(session)
            for freeze in plan.freezes:
                await key_service.freeze_key(
                    chain.key, operator_address=freeze.operator_address, role=freeze.role, reason=freeze.reason
                )
            for top_up in plan.top_ups:
                await self.insert_key_operation(
                    session,
                    operation=OutgoingOperation(
                        kind=OperationKind.TOP_UP,
                        status=OperationStatus.PENDING,
                        invoice_id=None,
                        chain_key=chain.key,
                        operator_address=top_up.operator_address,
                        # The Safe it pulls from; the runner refuses it once that is no longer the configured one.
                        destination_address=chain.treasury.treasury_safe_address,
                        recipient_address=top_up.recipient_address,
                        asset_symbol=top_up.asset.symbol,
                        token_address=top_up.asset.token_address,
                        amount_base_units=top_up.amount_base_units,
                    ),
                )
            for treasury_return in plan.treasury_returns:
                await self.insert_key_operation(
                    session,
                    operation=OutgoingOperation(
                        kind=OperationKind.TREASURY_RETURN,
                        status=OperationStatus.PENDING,
                        invoice_id=None,
                        chain_key=chain.key,
                        operator_address=treasury_return.operator_address,
                        recipient_address=chain.treasury.treasury_safe_address,
                        asset_symbol=treasury_return.asset.symbol,
                        token_address=treasury_return.asset.token_address,
                        amount_base_units=treasury_return.amount_base_units,
                    ),
                )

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
