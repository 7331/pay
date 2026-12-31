"""The money rules, worked out from values alone. Payments fill the amount due in chain
order, and what is left belongs to whoever sent it, less what already went back to them. Money no payment explains comes
last and is never sent back automatically, since we do not know whose it is."""

from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from pydantic import BaseModel, ConfigDict

from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.enums import SETTLED_BY_PAYMENT_STATUSES, InvoiceStatus
from app.payments.invoices.models import InvoiceSnapshot
from app.payments.invoices.tables import Invoice, InvoicePayment
from app.payments.price_quotes.service import get_asset_price_in_fiat
from app.shared.base_unit_converter import BaseUnitConverter

HUNDRED = Decimal(100)


class CreditPrices(BaseModel):
    """Prices a credit is valued at: fiat units (of a fiat invoice's currency, None on a coin-priced invoice) and USD,
    each per whole asset unit."""

    model_config = ConfigDict(frozen=True)

    asset_price_usd: Decimal
    asset_price_in_fiat: Decimal | None = None


class SenderRefundable(BaseModel):
    """What one sender may get back in one coin: its final money less the refunds that moved or may still move."""

    model_config = ConfigDict(frozen=True)

    sender: str
    sender_has_code: bool
    refundable_base_units: int


class RefundableSplit(BaseModel):
    model_config = ConfigDict(frozen=True)

    senders: list[SenderRefundable]
    unknown_sender_base_units: int


class InvoiceAccountingService:
    """What a credit makes of an invoice, what is still to pay, and each sender's refundable part."""

    def convert_to_whole_units(self, base_units: int, *, decimals: int) -> Decimal:
        return Decimal(base_units).scaleb(-decimals)

    def get_crypto_amount(self, invoice: Invoice) -> int:
        if invoice.crypto_amount_base_units is None:
            raise ValueError(f"invoice {invoice.id} asks for neither a fiat nor a crypto amount")
        return invoice.crypto_amount_base_units

    def apply_credit(
        self,
        invoice: Invoice,
        *,
        asset: AssetConfiguration,
        gross_received_base_units: int,
        minimum_refund_usd: Decimal,
        prices: CreditPrices,
    ) -> None:
        """Credits the rise from what the invoice received so far to ``gross_received_base_units``."""
        if (credit_base_units := gross_received_base_units - invoice.received_base_units) <= 0:
            return
        was_paid = invoice.status in SETTLED_BY_PAYMENT_STATUSES
        share_to_pay = 1 - invoice.accuracy_percent / HUNDRED
        if invoice.fiat_amount is not None:
            if (asset_price_in_fiat := prices.asset_price_in_fiat) is None:
                raise ValueError(f"invoice {invoice.id} needs a fiat price to credit")
            credited_fiat = invoice.credited_fiat_amount + (
                self.convert_to_whole_units(credit_base_units, decimals=asset.decimals) * asset_price_in_fiat
            )
            is_paid = was_paid or credited_fiat >= invoice.fiat_amount * share_to_pay
            invoice.credited_fiat_amount = credited_fiat
            if was_paid:
                invoice.excess_base_units += credit_base_units
            elif is_paid and (over_fiat := credited_fiat - invoice.fiat_amount) > 0:
                over_base_units = (over_fiat / asset_price_in_fiat).scaleb(asset.decimals)
                invoice.excess_base_units += min(credit_base_units, int(over_base_units.to_integral_value(ROUND_FLOOR)))
        else:
            due = self.get_crypto_amount(invoice)
            threshold = (Decimal(due) * share_to_pay).to_integral_value(ROUND_CEILING)
            is_paid = was_paid or gross_received_base_units >= threshold
            if was_paid:
                invoice.excess_base_units += credit_base_units
            elif is_paid:
                invoice.excess_base_units = max(0, gross_received_base_units - due)
        invoice.received_base_units = gross_received_base_units
        excess_usd = (
            self.convert_to_whole_units(invoice.excess_base_units, decimals=asset.decimals) * prices.asset_price_usd
        )
        if not is_paid:
            invoice.status = InvoiceStatus.UNDERPAID
        elif invoice.status == InvoiceStatus.OVERPAID or excess_usd >= minimum_refund_usd:
            invoice.status = InvoiceStatus.OVERPAID
        else:
            invoice.status = InvoiceStatus.PAID

    def compute_amount_due_and_remaining(self, snapshot: InvoiceSnapshot) -> tuple[int | None, int | None]:
        """(amount due, remaining) in base units, a fiat invoice's at its last quote (one that ended still shows what was
        asked); both None until a coin is picked."""
        invoice = snapshot.invoice
        if (asset := snapshot.asset) is None:
            return None, None
        if invoice.status in SETTLED_BY_PAYMENT_STATUSES:
            return invoice.amount_due_base_units, 0
        if invoice.fiat_amount is None:
            remaining = max(0, self.get_crypto_amount(invoice) - invoice.received_base_units)
        elif snapshot.latest_quote is None:
            return None, None
        elif (remaining_fiat := invoice.fiat_amount - invoice.credited_fiat_amount) <= 0:
            remaining = 0
        else:
            remaining = BaseUnitConverter().ceil_to_base_units(
                remaining_fiat / get_asset_price_in_fiat(snapshot.latest_quote),
                decimals=asset.decimals,
                quote_decimals=asset.quote_decimals,
            )
        return invoice.received_base_units + remaining, remaining

    def split_refundable(
        self,
        final_payments_in_chain_order: Sequence[InvoicePayment],
        *,
        received_base_units: int,
        filled_base_units: int,
        refunded_by_sender: dict[str, int],
    ) -> RefundableSplit:
        """Each sender's own unrefunded part after ``filled_base_units`` filled the amount due.
        Only ``received_base_units`` is shared out: rows past it (attributed but not yet credited) get nothing."""
        left_to_share = received_base_units
        left_to_fill = filled_base_units
        by_sender: dict[str, int] = {}
        has_code: dict[str, bool] = {}
        unknown = 0
        for payment in final_payments_in_chain_order:
            share = min(payment.amount_base_units, left_to_share)
            filling = min(share, left_to_fill)
            left_to_share -= share
            left_to_fill -= filling
            if (leftover := share - filling) <= 0:
                continue
            if payment.sender is None:
                unknown += leftover
                continue
            by_sender[payment.sender] = by_sender.get(payment.sender, 0) + leftover
            has_code[payment.sender] = has_code.get(payment.sender, False) or payment.sender_has_code
        return RefundableSplit(
            senders=[
                SenderRefundable(
                    sender=sender,
                    sender_has_code=has_code[sender],
                    refundable_base_units=max(0, amount - refunded_by_sender.get(sender, 0)),
                )
                for sender, amount in by_sender.items()
            ],
            # What no payment explains comes last.
            unknown_sender_base_units=unknown + max(0, left_to_share - left_to_fill),
        )
