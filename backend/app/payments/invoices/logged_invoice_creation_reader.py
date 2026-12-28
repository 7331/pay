from collections.abc import Iterable

from pydantic import JsonValue, TypeAdapter, ValidationError

from app.payments.invoices.models import DepositRecoveryRequest, InvoiceCreated, InvoiceDepositDerived

LOG_RECORD_ADAPTER = TypeAdapter(dict[str, JsonValue])


class LoggedInvoiceCreationReader:
    """Reads the deposits to find again from the API's log (``recover-deposit --from-log``)."""

    def read_logged_invoice_creations(self, log_lines: Iterable[str]) -> list[DepositRecoveryRequest]:
        """Every ``invoice_create`` or ``invoice_deposit_derive`` record in ``log_lines`` (``docker logs pay-7331-api``,
        with or without a compose prefix) that names its deposit and destination, first line per invoice id and chain.
        Other lines, and creation lines from before the deposit was logged, are skipped."""
        creations: dict[tuple[str, str], DepositRecoveryRequest] = {}
        for log_line in log_lines:
            json_start = log_line.find("{")
            if json_start < 0:
                continue
            try:
                record = LOG_RECORD_ADAPTER.validate_json(log_line[json_start:])
            except ValidationError:
                continue
            if record.get("operation") not in {InvoiceCreated.operation, InvoiceDepositDerived.operation}:
                continue
            try:
                creation = DepositRecoveryRequest.model_validate(record)
            except ValidationError:
                continue
            if creation.deposit_address is None:
                continue
            creations.setdefault((creation.invoice_id, creation.chain_key), creation)
        return list(creations.values())
