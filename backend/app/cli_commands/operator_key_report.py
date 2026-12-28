import typer

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.lifespan.resources import CLIInvoiceResources
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.models import OperatorKeyReport, OperatorKeyRow
from app.payments.settlements.operator_key_maintenance_service import OperatorKeyMaintenanceService
from app.payments.settlements.operator_keys import OperatorKeyAddresses


class OperatorKeyReporter:
    """The watcher's look at a chain's keys and treasury, nothing written, and the lines ``operator list-keys``,
    ``treasury status`` and ``reconcile`` print of it."""

    def get_key_addresses(self, wiring: InvoiceWiring, *, chain_key: str) -> OperatorKeyAddresses:
        if (key_addresses := wiring.operator_key_addresses.get(chain_key)) is None:
            raise typer.BadParameter(
                f"PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()} is not set here: run the CLI in the watcher container",
                param_hint="--chain",
            )
        return key_addresses

    async def read_report(self, resources: CLIInvoiceResources, *, chain: EVMChainConfiguration) -> OperatorKeyReport:
        rpc_client = resources.invoice_wiring.rpc_clients[chain.key]
        maintenance_service = OperatorKeyMaintenanceService(
            chain=chain,
            key_addresses=self.get_key_addresses(resources.invoice_wiring, chain_key=chain.key),
            session_factory=resources.database.session_factory,
            rpc_client=rpc_client,
        )

        async def read(endpoint: EVMRPCEndpoint) -> OperatorKeyReport:
            return await maintenance_service.build_report(endpoint, block_heads=await endpoint.read_block_heads())

        return await rpc_client.call_with_failover(read)

    def format_lines(self, report: OperatorKeyReport) -> list[str]:
        lines = [report.summary]
        for row in report.rows:
            lines.extend(self.format_key_lines(row))
        if report.treasury_balances:
            lines.append(f"  treasury Safe holds: {self.format_amounts(report.treasury_balances)}")
        lines.extend(f"  - {finding.message}" for finding in report.findings)
        return lines

    def format_key_lines(self, row: OperatorKeyRow) -> list[str]:
        nonce_text = f"nonce {row.latest_nonce} (allocator next {row.allocator_next_nonce})"
        lines = [
            f"  key {row.key_id if row.key_id is not None else '-'}\t{row.role}\t{row.status}\t{row.operator_address}"
            f"\t{nonce_text}\t{row.active_operations} active operations"
            + ("" if row.configured else "\tno longer configured")
        ]
        if row.reason:
            lines.append(f"    why: {row.reason}")
        if row.balances:
            lines.append(f"    holds: {self.format_amounts(row.balances)}")
        if row.allowances:
            lines.append("    allowance: " + ", ".join(f"{symbol} {text}" for symbol, text in row.allowances.items()))
        return lines

    def format_amounts(self, amount_by_symbol: dict[str, str]) -> str:
        return ", ".join(f"{amount} {symbol}" for symbol, amount in amount_by_symbol.items())
