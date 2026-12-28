import typer

from app.lifespan.composition import open_cli_database
from app.payments.chain_watcher.enums import HostOperatorAlertKind
from app.payments.chain_watcher.host_operator_alerts import HostOperatorAlertFindingBuilder
from app.payments.chain_watcher.operator_alert_recorder import (
    HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
    OperatorAlertRecorder,
)
from app.payments.invoices.configuration import read_invoice_settings
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIdsParser


class HostOperatorAlertCommand:
    """Runs ``record-operator-alert`` for the host's backup units. Needs Postgres only."""

    async def record_host_operator_alert(self, kind: HostOperatorAlertKind, *, detail: str | None) -> bool:
        """Record the alert; False when no operator account exists to record it on."""
        async with open_cli_database() as database:
            recording = await OperatorAlertRecorder(
                session_factory=database.session_factory,
                operator_alert_account_id=OperatorAccountIdsParser().find_operator_alert_account_id(
                    read_invoice_settings().operator_account_ids_text
                ),
                problem_cleared_after=HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
            ).record_new_findings(
                [HostOperatorAlertFindingBuilder().build_host_operator_alert_finding(kind, detail=detail)],
                chain_key=None,
            )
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
