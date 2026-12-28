from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoices.csv_time_formatter import CSVTimeFormatter
from app.payments.invoices.invoice_export_batch import InvoiceExportBatch
from app.payments.invoices.invoice_export_movement_row_builder import InvoiceExportMovementRowBuilder
from app.payments.invoices.invoice_export_payment_row_builder import InvoiceExportPaymentRowBuilder
from app.payments.invoices.spreadsheet_text_neutralizer import SpreadsheetTextNeutralizer
from app.payments.invoices.tables import Invoice
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoiceExportRowBuilder:
    """Builds an invoice's rows of the export: its own, then one per payment, wrong-coin payment, sweep and refund,
    each repeating the invoice's columns."""

    def __init__(self, chains_service: ChainsService) -> None:
        self.chains_service = chains_service
        self.chain_facts_service = ChainFactsService()
        self.payment_row_builder = InvoiceExportPaymentRowBuilder()
        self.movement_row_builder = InvoiceExportMovementRowBuilder()
        self.csv_time_formatter = CSVTimeFormatter()
        self.spreadsheet_text_neutralizer = SpreadsheetTextNeutralizer()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def build_invoice_rows(self, invoice: Invoice, *, batch: InvoiceExportBatch) -> list[dict[str, str]]:
        chain = self.chains_service.chains_by_key.get(invoice.chain_key)
        asset = (
            self.chain_facts_service.find_asset(chain, symbol=invoice.asset_symbol)
            if chain is not None and invoice.asset_symbol
            else None
        )
        invoice_columns = self.build_invoice_columns(invoice, asset=asset)
        rows = [
            {
                **invoice_columns,
                "row_kind": "invoice",
                "occurred_at": self.csv_time_formatter.format_time(invoice.created_at),
            }
        ]
        if chain is None:
            # A chain no longer enabled here: its amounts cannot be read without its decimals.
            return rows
        quotes = batch.quotes_by_invoice.get(invoice.id, [])
        if asset is not None:
            rows.extend(
                self.payment_row_builder.build_payment_row(
                    invoice_columns, payment=payment, invoice=invoice, asset=asset, quotes=quotes
                )
                for payment in batch.payments_by_invoice.get(invoice.id, [])
            )
            rows.extend(
                self.payment_row_builder.build_monero_payment_rows(
                    invoice_columns,
                    monero_payments=batch.monero_payments_by_invoice.get(invoice.id, []),
                    invoice=invoice,
                    chain=chain,
                    asset=asset,
                )
            )
        rows.extend(
            self.payment_row_builder.build_stray_payment_row(
                invoice_columns, stray_payment=stray_payment, invoice=invoice, chain=chain
            )
            for stray_payment in batch.stray_payments_by_invoice.get(invoice.id, [])
        )
        sweep_events = (
            batch.sweep_events_by_deposit.get((invoice.chain_key, invoice.deposit_address), [])
            if invoice.deposit_address is not None
            else []
        )
        operations = batch.operations_by_invoice.get(invoice.id, [])
        rows.extend(
            self.movement_row_builder.build_sweep_rows(
                invoice_columns, sweep_events=sweep_events, operations=operations, chain=chain
            )
        )
        rows.extend(self.movement_row_builder.build_refund_rows(invoice_columns, operations=operations, chain=chain))
        return rows

    def build_invoice_columns(self, invoice: Invoice, *, asset: AssetConfiguration | None) -> dict[str, str]:
        return {
            "invoice_id": invoice.id,
            "invoice_created_at": self.csv_time_formatter.format_time(invoice.created_at),
            "order_id": self.spreadsheet_text_neutralizer.neutralize_formula_text(invoice.order_id),
            "invoice_status": invoice.status.value,
            "is_partial_payment_accepted": "true" if invoice.partial else "false",
            "has_late_payment": "true" if invoice.late_payment else "false",
            "note": self.spreadsheet_text_neutralizer.neutralize_formula_text(invoice.note),
            "price_amount": self.build_price_amount_text(invoice, asset=asset),
            "price_currency": invoice.fiat_currency or (asset.symbol if asset is not None else ""),
            "chain_id": invoice.chain_key if invoice.asset_symbol is not None else "",
            "asset_symbol": asset.symbol if asset is not None else "",
            "amount_due": self.decimal_amount_formatter.format_base_units(
                invoice.amount_due_base_units, decimals=asset.decimals
            )
            if asset is not None and invoice.amount_due_base_units is not None
            else "",
            "amount_received": self.decimal_amount_formatter.format_base_units(
                invoice.received_base_units, decimals=asset.decimals
            )
            if asset is not None
            else "",
            "destination_address": invoice.destination_address,
            "deposit_address": invoice.deposit_address or "",
            "paid_at": self.csv_time_formatter.format_time(invoice.paid_at),
            "payment_link_id": invoice.payment_link_id or "",
        }

    def build_price_amount_text(self, invoice: Invoice, *, asset: AssetConfiguration | None) -> str:
        """The fiat price, or the coin amount asked; blank for a coin of a chain no longer enabled here, whose decimals
        are unknown."""
        if invoice.fiat_amount is not None:
            return format(invoice.fiat_amount, "f")
        if asset is None or invoice.crypto_amount_base_units is None:
            return ""
        return self.decimal_amount_formatter.format_base_units(
            invoice.crypto_amount_base_units, decimals=asset.decimals
        )
