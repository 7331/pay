from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import ChainConfiguration
from app.payments.invoices.csv_time_formatter import CsvTimeFormatter
from app.payments.invoices.tables import DepositSweepEvent
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoiceExportMovementRowBuilder:
    """Builds the export's rows of money that left: sweeps to the receiver and refunds to a payer."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.operation_facts_service = OperationFactsService()
        self.csv_time_formatter = CsvTimeFormatter()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def build_sweep_rows(
        self,
        invoice_columns: dict[str, str],
        *,
        sweep_events: list[DepositSweepEvent],
        operations: list[OperationValue],
        chain: ChainConfiguration,
    ) -> list[dict[str, str]]:
        """Every final sweep in every coin (the factory's ``DepositSwept``), then the gateway's sweeps under way or failed,
        which name no coin or amount (they move whatever the deposit holds), as the Invoice resource's ``sweeps``."""
        asset_by_token_address = {asset.token_address: asset for asset in chain.assets}
        rows: list[dict[str, str]] = []
        for event in sweep_events:
            sweep_asset = asset_by_token_address.get(event.token_address)
            if sweep_asset is None:
                continue
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "sweep",
                    "occurred_at": self.csv_time_formatter.format_time(event.created_at),
                    "row_status": "final",
                    "row_asset_symbol": sweep_asset.symbol,
                    "row_amount": self.decimal_amount_formatter.format_base_units(
                        event.amount_base_units, decimals=sweep_asset.decimals
                    ),
                    "transaction_hash": event.transaction_hash,
                    "block_number": str(event.block_number),
                    "from_address": event.deposit_address,
                    "to_address": event.destination_address,
                }
            )
        for operation in operations:
            if operation.kind != OperationKind.SWEEP or self.operation_facts_service.is_sweep_for_another_key(
                operation
            ):
                continue
            if not (
                self.operation_facts_service.is_active(operation.status) or operation.status == OperationStatus.FAILED
            ):
                continue
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "sweep",
                    "occurred_at": self.csv_time_formatter.format_time(operation.created_at),
                    "row_status": operation.status.value,
                    "transaction_hash": operation.transaction_hash or "",
                    "from_address": invoice_columns["deposit_address"],
                    "to_address": invoice_columns["destination_address"],
                }
            )
        return rows

    def build_refund_rows(
        self, invoice_columns: dict[str, str], *, operations: list[OperationValue], chain: ChainConfiguration
    ) -> list[dict[str, str]]:
        """Every refund attempt with its status, as the account view of the Invoice resource lists them."""
        rows: list[dict[str, str]] = []
        for operation in operations:
            if operation.kind != OperationKind.REFUND:
                continue
            refund_asset = self.chain_facts_service.find_asset(chain, symbol=operation.asset_symbol or "")
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "refund",
                    "occurred_at": self.csv_time_formatter.format_time(operation.created_at),
                    "row_status": operation.status.value,
                    "row_asset_symbol": refund_asset.symbol
                    if refund_asset is not None
                    else (operation.asset_symbol or ""),
                    "row_amount": self.decimal_amount_formatter.format_base_units(
                        operation.amount_base_units or 0, decimals=refund_asset.decimals
                    )
                    if refund_asset is not None
                    else "",
                    "transaction_hash": operation.transaction_hash or "",
                    # Paid from the operator's float, never from the deposit (PLAN.md section 6).
                    "to_address": operation.recipient_address or "",
                }
            )
        return rows
