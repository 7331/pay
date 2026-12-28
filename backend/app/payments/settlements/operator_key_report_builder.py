from app.infrastructure.safe_api.client import SafeAPIClient
from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration
from app.payments.settlements.models import OperatorKeyPlan, OperatorKeyReadings, OperatorKeyReport, OperatorKeyRow
from app.payments.settlements.operator_key_assets import OperatorKeyAssetsService
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_keys import OperatorKeyAddresses, OperatorKeyStateValue
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class OperatorKeyReportBuilder:
    """Builds the operator key report ``reconcile`` and ``operator list-keys`` print, from one look's readings and
    plan (``operator_key_maintenance_service.py``)."""

    def __init__(self, *, chain: EVMChainConfiguration, key_addresses: OperatorKeyAddresses) -> None:
        self.chain = chain
        self.key_addresses = key_addresses
        self.safe_api_client = SafeAPIClient()
        self.operator_key_assets_service = OperatorKeyAssetsService()
        self.operator_key_facts_service = OperatorKeyFactsService()

    def build_report(self, readings: OperatorKeyReadings, *, plan: OperatorKeyPlan) -> OperatorKeyReport:
        chain = self.chain
        assets = (
            self.operator_key_assets_service.list_top_up_assets(chain)
            if ChainFactsService().has_enabled_treasury(chain)
            else [ChainFactsService().get_native_asset(chain)]
        )
        state_by_address = {state.operator_address: state for state in readings.key_states}
        addresses = list(
            dict.fromkeys([*self.operator_key_facts_service.list_all_addresses(self.key_addresses), *state_by_address])
        )
        rows = [
            self.build_row(address, state=state_by_address.get(address), assets=assets, readings=readings)
            for address in addresses
        ]
        treasury_balances = {
            asset.symbol: self.format_amount(readings.treasury_balances.get(asset.symbol), asset=asset)
            for asset in assets
            if asset.symbol in readings.treasury_balances
        }
        return OperatorKeyReport(
            summary=self.build_summary(rows, plan=plan),
            rows=rows,
            treasury_balances=treasury_balances,
            findings=plan.findings,
        )

    def build_row(
        self,
        address: str,
        *,
        state: OperatorKeyStateValue | None,
        assets: list[AssetConfiguration],
        readings: OperatorKeyReadings,
    ) -> OperatorKeyRow:
        role = self.operator_key_facts_service.find_role(self.key_addresses, address=address) or (
            state.role if state is not None else None
        )
        return OperatorKeyRow(
            key_id=state.key_id if state is not None else None,
            operator_address=address,
            role=role.value if role is not None else "",
            status=state.status.value if state is not None else "not recorded yet",
            reason=state.reason if state is not None else "",
            configured=address in self.operator_key_facts_service.list_all_addresses(self.key_addresses),
            latest_nonce=readings.latest_nonce_by_address.get(address),
            allocator_next_nonce=readings.next_nonce_by_address.get(address),
            active_operations=readings.active_operation_counts.get(address, 0),
            balances={
                asset.symbol: self.format_amount(readings.balances[address].get(asset.symbol), asset=asset)
                for asset in assets
                if address in readings.balances
            },
            allowances={
                symbol: self.format_allowance(allowance, asset=asset, block_timestamp=readings.block_timestamp)
                for symbol, allowance in readings.allowances.get(address, {}).items()
                if (asset := ChainFactsService().find_asset(self.chain, symbol=symbol)) is not None
            },
        )

    def build_summary(self, rows: list[OperatorKeyRow], *, plan: OperatorKeyPlan) -> str:
        treasury_text = (
            f"treasury Safe {self.chain.treasury.treasury_safe_address}"
            if ChainFactsService().has_enabled_treasury(self.chain)
            else "no treasury Safe (top-ups off)"
        )
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        return (
            f"{len(rows)} keys ({', '.join(f'{count} {status}' for status, count in sorted(counts.items()))}); "
            f"{treasury_text}; {len(plan.top_ups)} top-ups and {len(plan.treasury_returns)} returns due"
        )

    def format_allowance(
        self, allowance: TokenAllowance | None, *, asset: AssetConfiguration, block_timestamp: int
    ) -> str:
        if allowance is None:
            return "unreadable"
        available = self.safe_api_client.available_allowance_of(allowance, block_timestamp=block_timestamp)
        return (
            f"{self.format_amount(available, asset=asset)} of {self.format_amount(allowance.amount, asset=asset)} left"
        )

    def format_amount(self, amount: int | None, *, asset: AssetConfiguration) -> str:
        return (
            "unreadable"
            if amount is None
            else DecimalAmountFormatter().format_base_units(amount, decimals=asset.decimals)
        )
