import typer

from app.lifespan.cli_resources_opener import CLIResourcesOpener
from app.payments.chain_watcher.enums import HostOperatorAlertKind
from app.payments.chain_watcher.host_operator_alerts import HOST_OPERATOR_ALERT_MESSAGES
from app.payments.chain_watcher.models import ReconciliationFinding
from app.payments.chain_watcher.operator_alert_recorder import (
    HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
    OperatorAlertRecorder,
)
from app.payments.invoices.configuration import InvoiceConfigurationReader
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIDsParser


class HostOperatorAlertCommand:
    """Runs ``record-operator-alert`` for the host's backup units. Needs Postgres only."""

    async def record_host_operator_alert(self, kind: HostOperatorAlertKind, *, detail: str | None) -> bool:
        """Record the alert; False when no operator account exists to record it on."""
        message = HOST_OPERATOR_ALERT_MESSAGES[kind]
        finding = ReconciliationFinding(
            problem_key=kind.value,
            alert_kind=kind.value,
            invoice_id=None,
            message=f"{message} ({detail})" if detail else message,
            columns={"kind": kind.value, "detail": detail or ""},
        )
        async with CLIResourcesOpener().open_cli_database() as resources:
            recording = await OperatorAlertRecorder(
                session_factory=resources.database.session_factory,
                operator_alert_account_id=OperatorAccountIDsParser().find_operator_alert_account_id(
                    InvoiceConfigurationReader().read_invoice_settings().operator_account_ids_text
                ),
                public_base_url=resources.public_base_url,
                chains_service=resources.chains_service,
                problem_cleared_after=HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
            ).record_new_findings([finding], chain_key=None)
        if not recording.alerted_problem_keys:
            typer.echo(f"{kind.value}: already alerted and still open, no reminder due")
            return True
        if not recording.operator_account_found:
            typer.echo(
                f"{kind.value}: logged only, PAY_OPERATOR_ACCOUNT_IDS is empty or its first id names no account",
                err=True,
            )
            return False
        typer.echo(f"{kind.value}: operator.alert recorded on the operator account")
        return True
