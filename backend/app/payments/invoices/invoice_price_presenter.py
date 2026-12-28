from decimal import ROUND_HALF_UP, Decimal

from app.payments.invoices.accounting_service import InvoiceAccountingService
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import EstimatedValue, InvoicePrice
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

CENT = Decimal("0.01")


class InvoicePricePresenter:
    """Shows what an invoice or a quantity link asks and what that is worth in USD and EUR."""

    def present_fiat_price(self, fiat_amount: Decimal, *, fiat_currency: str) -> InvoicePrice:
        """Two decimals; also a quantity link's price (payments/payment_links)."""
        return InvoicePrice(amount=str(fiat_amount.quantize(CENT)), currency=fiat_currency)

    def present_price(self, snapshot: InvoiceSnapshot) -> InvoicePrice:
        """The fiat price, or the coin amount asked (a coin-priced invoice has its coin from the start). A coin taken out
        of the configuration since leaves the amount null (blank in the CSV export): its decimals are unknown, and an
        invoice that cannot be shown would also stop the watcher from expiring the chain's others."""
        invoice = snapshot.invoice
        if invoice.fiat_currency is not None and invoice.fiat_amount is not None:
            return self.present_fiat_price(invoice.fiat_amount, fiat_currency=invoice.fiat_currency)
        asset = snapshot.asset
        if asset is None or invoice.crypto_amount_base_units is None:
            return InvoicePrice(amount=None, currency=invoice.asset_symbol or "")
        return InvoicePrice(
            amount=DecimalAmountFormatter().format_base_units(
                invoice.crypto_amount_base_units, decimals=asset.decimals
            ),
            currency=asset.symbol,
        )

    def present_fiat_value(
        self, fiat_amount: Decimal, *, fiat_currency: str, eur_price_usd: Decimal | None
    ) -> EstimatedValue:
        """A USD or EUR amount's USD and EUR worth (the other one null without a EUR price)."""
        usd = fiat_amount if fiat_currency == "USD" else None
        if fiat_currency == "EUR" and eur_price_usd is not None:
            usd = fiat_amount * eur_price_usd
        eur = fiat_amount if fiat_currency == "EUR" else None
        if fiat_currency == "USD" and eur_price_usd is not None:
            eur = fiat_amount / eur_price_usd
        return EstimatedValue(
            usd=str(usd.quantize(CENT, ROUND_HALF_UP)) if usd is not None else None,
            eur=str(eur.quantize(CENT, ROUND_HALF_UP)) if eur is not None else None,
        )

    def present_estimated_value(
        self, snapshot: InvoiceSnapshot, *, amount_due_base_units: int | None
    ) -> EstimatedValue:
        invoice = snapshot.invoice
        prices = snapshot.prices
        if invoice.fiat_currency is not None and invoice.fiat_amount is not None:
            quote = snapshot.latest_quote
            eur_price_usd = quote.eur_price_usd if quote is not None else (prices.eur_price_usd if prices else None)
            return self.present_fiat_value(
                invoice.fiat_amount, fiat_currency=invoice.fiat_currency, eur_price_usd=eur_price_usd
            )
        asset = snapshot.asset
        if prices is None or asset is None or amount_due_base_units is None:
            return EstimatedValue(usd=None, eur=None)
        usd_value = (
            InvoiceAccountingService().convert_to_whole_units(amount_due_base_units, decimals=asset.decimals)
            * prices.asset_prices_usd[asset.symbol]
        )
        return EstimatedValue(
            usd=str(usd_value.quantize(CENT, ROUND_HALF_UP)),
            eur=str((usd_value / prices.eur_price_usd).quantize(CENT, ROUND_HALF_UP)),
        )
