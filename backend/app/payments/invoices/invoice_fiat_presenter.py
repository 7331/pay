from decimal import ROUND_HALF_UP, Decimal

from app.payments.invoices.accounting_service import InvoiceAccountingService
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import InvoiceFiat

CENT = Decimal("0.01")


class InvoiceFiatPresenter:
    """Shows what an invoice or a quantity link is worth in USD and EUR."""

    def present_fiat_amount(
        self, fiat_amount: Decimal, *, fiat_currency: str, eur_price_usd: Decimal | None
    ) -> InvoiceFiat:
        """A USD or EUR amount with its USD and EUR worth (the other one null without a EUR price); also a quantity
        link's amount (payments/payment_links)."""
        usd = fiat_amount if fiat_currency == "USD" else None
        if fiat_currency == "EUR" and eur_price_usd is not None:
            usd = fiat_amount * eur_price_usd
        eur = fiat_amount if fiat_currency == "EUR" else None
        if fiat_currency == "USD" and eur_price_usd is not None:
            eur = fiat_amount / eur_price_usd
        return InvoiceFiat(
            currency=fiat_currency,
            amount=str(fiat_amount.quantize(CENT)),
            usd=str(usd.quantize(CENT, ROUND_HALF_UP)) if usd is not None else None,
            eur=str(eur.quantize(CENT, ROUND_HALF_UP)) if eur is not None else None,
        )

    def present_fiat(self, snapshot: InvoiceSnapshot, *, amount_due_base_units: int | None) -> InvoiceFiat:
        invoice = snapshot.invoice
        prices = snapshot.prices
        if invoice.fiat_currency is not None and invoice.fiat_amount is not None:
            quote = snapshot.latest_quote
            eur_price_usd = quote.eur_price_usd if quote is not None else (prices.eur_price_usd if prices else None)
            return self.present_fiat_amount(
                invoice.fiat_amount, fiat_currency=invoice.fiat_currency, eur_price_usd=eur_price_usd
            )
        asset = snapshot.asset
        if prices is None or asset is None or amount_due_base_units is None:
            return InvoiceFiat(currency=None, amount=None, usd=None, eur=None)
        usd_value = (
            InvoiceAccountingService().convert_to_whole_units(amount_due_base_units, decimals=asset.decimals)
            * prices.asset_prices_usd[asset.symbol]
        )
        return InvoiceFiat(
            currency=None,
            amount=None,
            usd=str(usd_value.quantize(CENT, ROUND_HALF_UP)),
            eur=str((usd_value / prices.eur_price_usd).quantize(CENT, ROUND_HALF_UP)),
        )
