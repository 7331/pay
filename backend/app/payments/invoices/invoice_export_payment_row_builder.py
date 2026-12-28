from datetime import UTC, datetime

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, ChainConfiguration, MoneroChainConfiguration
from app.payments.invoices.csv_time_formatter import CsvTimeFormatter
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.payments.invoices.tables import Invoice, InvoicePayment, InvoiceStrayPayment, MoneroPayment
from app.payments.price_quotes.models import QuoteValue
from app.payments.price_quotes.quote_facts_service import QuoteFactsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoiceExportPaymentRowBuilder:
    """Builds the export's rows of money that came in: payments, Monero outputs and wrong-coin payments."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.quote_facts_service = QuoteFactsService()
        self.csv_time_formatter = CsvTimeFormatter()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def build_payment_row(
        self,
        invoice_columns: dict[str, str],
        *,
        payment: InvoicePayment,
        invoice: Invoice,
        asset: AssetConfiguration,
        quotes: list[QuoteValue],
    ) -> dict[str, str]:
        quote = self.find_quote_live_at(quotes, block_timestamp=payment.block_timestamp)
        return {
            **invoice_columns,
            "row_kind": "payment",
            "occurred_at": self.csv_time_formatter.format_block_time(payment.block_timestamp),
            "row_status": "final" if payment.final else "confirming",
            "row_asset_symbol": asset.symbol,
            "row_amount": self.decimal_amount_formatter.format_base_units(
                payment.amount_base_units, decimals=asset.decimals
            ),
            "asset_price_usd": self.decimal_amount_formatter.format_decimal_text(quote.asset_price_usd)
            if quote is not None
            else "",
            "transaction_hash": payment.transaction_hash or "",
            "block_number": str(payment.block_number),
            "from_address": payment.sender or "",
            "to_address": invoice.deposit_address or "",
        }

    def find_quote_live_at(self, quotes: list[QuoteValue], *, block_timestamp: int | None) -> QuoteValue | None:
        """The newest quote live at a payment's block time."""
        if block_timestamp is None:
            return None
        moment = datetime.fromtimestamp(block_timestamp, tz=UTC)
        live_quotes = [quote for quote in quotes if self.quote_facts_service.is_live_at(quote, moment=moment)]
        return live_quotes[-1] if live_quotes else None

    def build_monero_payment_rows(
        self,
        invoice_columns: dict[str, str],
        *,
        monero_payments: list[MoneroPayment],
        invoice: Invoice,
        chain: ChainConfiguration,
        asset: AssetConfiguration,
    ) -> list[dict[str, str]]:
        """Credited outputs only, as the Invoice resource lists them; a Monero sender is never known (ring signatures)."""
        match chain:
            case MoneroChainConfiguration():
                confirmations_final = MoneroPaymentRules().get_invoice_confirmations_final(invoice, chain=chain)
                return [
                    {
                        **invoice_columns,
                        "row_kind": "payment",
                        "occurred_at": self.csv_time_formatter.format_time(monero_payment.first_seen_at),
                        "row_status": "final"
                        if MoneroPaymentRules().is_counted_at_final(
                            monero_payment,
                            tip_height=invoice.latest_reading_block_number,
                            confirmations_final=confirmations_final,
                        )
                        else "confirming",
                        "row_asset_symbol": asset.symbol,
                        "row_amount": self.decimal_amount_formatter.format_base_units(
                            monero_payment.amount_piconero, decimals=asset.decimals
                        ),
                        "transaction_hash": monero_payment.txid,
                        "block_number": str(monero_payment.block_height)
                        if monero_payment.block_height is not None
                        else "",
                        "to_address": invoice.deposit_address or "",
                    }
                    for monero_payment in monero_payments
                    if MoneroPaymentRules().is_credited(monero_payment)
                ]
            case _:
                return []

    def build_stray_payment_row(
        self,
        invoice_columns: dict[str, str],
        *,
        stray_payment: InvoiceStrayPayment,
        invoice: Invoice,
        chain: ChainConfiguration,
    ) -> dict[str, str]:
        stray_asset = self.chain_facts_service.find_asset(chain, symbol=stray_payment.asset_symbol)
        return {
            **invoice_columns,
            "row_kind": "stray_payment",
            "occurred_at": self.csv_time_formatter.format_block_time(stray_payment.block_timestamp),
            "row_status": "final" if stray_payment.final else "confirming",
            "row_asset_symbol": stray_payment.asset_symbol,
            "row_amount": self.decimal_amount_formatter.format_base_units(
                stray_payment.amount_base_units, decimals=stray_asset.decimals
            )
            if stray_asset is not None
            else "",
            "transaction_hash": stray_payment.transaction_hash or "",
            "block_number": str(stray_payment.block_number),
            "from_address": stray_payment.sender or "",
            "to_address": invoice.deposit_address or "",
        }
