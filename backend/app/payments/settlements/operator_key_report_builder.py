from app.infrastructure.safe_api.client import SafeApiClient
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, EvmChainConfiguration
from app.payments.settlements.models import OperatorKeyPlan, OperatorKeyReadings, OperatorKeyReport, OperatorKeyRow
from app.payments.settlements.operator_key_assets import OperatorKeyAssetsService
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_keys import OperatorKeyAddresses
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class OperatorKeyReportBuilder:
    """Builds the operator key report ``reconcile`` and ``operator list-keys`` print, from one look's readings and
    plan (``operator_key_maintenance_service.py``)."""

    def __init__(self, *, chain: EvmChainConfiguration, key_addresses: OperatorKeyAddresses) -> None:
        self.chain = chain
        self.key_addresses = key_addresses
        self.safe_api_client = SafeApiClient()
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

        def amount_text(amount: int | None, *, asset: AssetConfiguration) -> str:
            return (
                "unreadable"
                if amount is None
                else DecimalAmountFormatter().format_base_units(amount, decimals=asset.decimals)
            )

        rows: list[OperatorKeyRow] = []
        for address in addresses:
            state = state_by_address.get(address)
            role = self.operator_key_facts_service.find_role(self.key_addresses, address=address) or (
                state.role if state is not None else None
            )
            allowances = readings.allowances.get(address, {})
            rows.append(
                OperatorKeyRow(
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
                        asset.symbol: amount_text(readings.balances[address].get(asset.symbol), asset=asset)
                        for asset in assets
                        if address in readings.balances
                    },
                    allowances={
                        symbol: "unreadable"
                        if allowance is None
                        else amount_text(
                            self.safe_api_client.available_allowance_of(
                                allowance, block_timestamp=readings.block_timestamp
                            ),
                            asset=asset,
                        )
                        + f" of {amount_text(allowance.amount, asset=asset)} left"
                        for symbol, allowance in allowances.items()
                        if (asset := ChainFactsService().find_asset(chain, symbol=symbol)) is not None
                    },
                )
            )
        treasury_balances = {
            asset.symbol: amount_text(readings.treasury_balances.get(asset.symbol), asset=asset)
            for asset in assets
            if asset.symbol in readings.treasury_balances
        }
        treasury_text = (
            f"treasury Safe {chain.treasury.treasury_safe_address}"
            if ChainFactsService().has_enabled_treasury(chain)
            else "no treasury Safe (top-ups off)"
        )
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        return OperatorKeyReport(
            summary=f"{len(rows)} keys ({', '.join(f'{count} {status}' for status, count in sorted(counts.items()))}); "
            f"{treasury_text}; {len(plan.top_ups)} top-ups and {len(plan.treasury_returns)} returns due",
            rows=rows,
            treasury_balances=treasury_balances,
            findings=plan.findings,
        )
