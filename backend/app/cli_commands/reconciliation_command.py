import typer

from app.cli_commands.operator_key_report_formatter import OperatorKeyReportFormatter
from app.cli_commands.operator_key_report_reader import OperatorKeyReportReader
from app.infrastructure.monero_sidecar_api.configuration import read_monero_sidecar_settings
from app.lifespan.composition import open_cli_invoice_resources
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.models import ReconciliationCheckResult
from app.payments.chain_watcher.monero_reconciliation import MoneroReconciliationService
from app.payments.chain_watcher.reconciliation_service import ReconciliationService
from app.payments.chains.models import EvmChainConfiguration, MoneroChainConfiguration


class ReconciliationCommand:
    """Runs ``reconcile``: every check of one chain and its operator key report, read only."""

    async def reconcile(self, chain_key: str) -> bool:
        """Print every check's summary and findings; True when nothing needs the operator."""
        operator_key_report = None
        async with open_cli_invoice_resources() as resources, resources.database.session_factory() as session:
            chain = resources.invoice_wiring.chains_service.get_chain(chain_key)
            check_results = await ReconciliationService(
                session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
            ).run_every_check(chain)
            match chain:
                case MoneroChainConfiguration():
                    check_results.insert(
                        0,
                        await MoneroReconciliationService(
                            scanner_reader=resources.invoice_wiring.monero_sidecar,
                            heartbeat_service=WatcherHeartbeatService(resources.redis_client.client),
                            sidecar_is_configured=bool(read_monero_sidecar_settings().monero_sidecar_url),
                        ).check_monero_scanner(chain),
                    )
                case EvmChainConfiguration() if chain.key in resources.invoice_wiring.operator_key_addresses:
                    operator_key_report = await OperatorKeyReportReader().read_report(resources, chain=chain)
        for check_result in check_results:
            self.print_check_result(check_result)
        if operator_key_report is not None:
            verdict = f"{len(operator_key_report.findings)} need attention" if operator_key_report.findings else "clean"
            typer.echo(f"== operator_keys: {verdict}")
            for line in OperatorKeyReportFormatter().format_lines(operator_key_report):
                typer.echo(f"  {line}")
        return not any(check_result.findings for check_result in check_results) and not (
            operator_key_report is not None and operator_key_report.findings
        )

    def print_check_result(self, check_result: ReconciliationCheckResult) -> None:
        verdict = (
            f"{len(check_result.findings)} need attention"
            if check_result.findings
            else f"warning, {check_result.warning}"
            if check_result.warning
            else "clean"
        )
        typer.echo(f"== {check_result.check_name}: {verdict} ({check_result.summary})")
        if check_result.findings:
            for line in self.format_findings_table(check_result):
                typer.echo(line)
            for finding in check_result.findings:
                typer.echo(f"  - {finding.message}")

    def format_findings_table(self, check_result: ReconciliationCheckResult) -> list[str]:
        """The findings' columns as a plain fixed-width table, the columns in first-seen order."""
        column_names: list[str] = []
        for finding in check_result.findings:
            column_names.extend(name for name in finding.columns if name not in column_names)
        rows = [[finding.columns.get(name, "") for name in column_names] for finding in check_result.findings]
        widths = [max(len(name), *(len(row[index]) for row in rows)) for index, name in enumerate(column_names)]
        return [
            "  " + "  ".join(cell.ljust(width) for cell, width in zip(cells, widths, strict=True)).rstrip()
            for cells in [column_names, ["-" * width for width in widths], *rows]
        ]
