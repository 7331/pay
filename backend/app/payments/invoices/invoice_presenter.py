from datetime import UTC, datetime

from app.payments.accounts.models import SellerSupportContact
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_amount_due_calculator import InvoiceAmountDueCalculator
from app.payments.invoices.invoice_facts_service import InvoiceFactsService
from app.payments.invoices.invoice_movements_presenter import InvoiceMovementsPresenter
from app.payments.invoices.invoice_price_presenter import InvoicePricePresenter
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import (
    InvoiceAccountResponse,
    InvoicePublicPayment,
    InvoicePublicResponse,
    InvoiceQuote,
    InvoiceSellerSupportContact,
    PaymentOption,
)
from app.payments.invoices.monero_invoice_presenter import MoneroInvoicePresenter
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.payments.invoices.payment_options import PaymentOptionPresenter
from app.payments.invoices.payment_uris import PaymentURIBuilder
from app.payments.invoices.refund_offer_presenter import RefundOfferPresenter
from app.payments.invoices.stray_payment_presenter import StrayPaymentPresenter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoicePresenter:
    """Invoice rows to the Invoice resource (PLAN.md section 7.1), as the payer and as the account see it; the API and
    the account events both read it here."""

    def __init__(self) -> None:
        self.chain_presenter = ChainPresenter()
        self.payment_option_presenter = PaymentOptionPresenter()
        self.payment_uri_builder = PaymentURIBuilder()
        self.invoice_amount_due_calculator = InvoiceAmountDueCalculator()
        self.invoice_price_presenter = InvoicePricePresenter()
        self.invoice_movements_presenter = InvoiceMovementsPresenter()
        self.refund_offer_presenter = RefundOfferPresenter()
        self.stray_payment_presenter = StrayPaymentPresenter()
        self.monero_invoice_presenter = MoneroInvoicePresenter()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def present_public_invoice(self, snapshot: InvoiceSnapshot) -> InvoicePublicResponse:
        invoice = snapshot.invoice
        asset = snapshot.asset
        chain = snapshot.chain
        amount_due, remaining = self.invoice_amount_due_calculator.compute_amount_due_and_remaining(snapshot)
        quote = snapshot.latest_quote
        show_payment = asset is not None and invoice.status != InvoiceStatus.AWAITING_ASSET
        payment_asset = asset if show_payment else None
        monero_confirmations = (
            self.monero_invoice_presenter.find_confirmations(snapshot) if payment_asset is not None else None
        )
        return InvoicePublicResponse(
            id=invoice.id,
            url=f"{snapshot.public_base_url}/i/{invoice.id}",
            status=invoice.status,
            is_partial_payment_accepted=invoice.partial,
            has_late_payment=invoice.late_payment,
            is_sweep_blocked=invoice.sweep_blocked,
            # By the pick itself: a coin the gateway no longer lists still names its network. A network switched off
            # has nothing to show.
            chain=self.chain_presenter.present_chain(chain)
            if chain is not None and invoice.asset_symbol is not None
            else None,
            asset=self.chain_presenter.present_asset(payment_asset) if payment_asset is not None else None,
            payment_options=self.present_payment_options(snapshot),
            deposit_address=invoice.deposit_address if show_payment else None,
            amount_due=self.format_optional_base_units(amount_due, asset=payment_asset),
            amount_received=self.format_optional_base_units(invoice.received_base_units, asset=payment_asset),
            amount_remaining=self.format_optional_base_units(remaining, asset=payment_asset),
            price=self.invoice_price_presenter.present_price(snapshot),
            estimated_value=self.invoice_price_presenter.present_estimated_value(
                snapshot, amount_due_base_units=amount_due
            ),
            quote=InvoiceQuote(
                asset_price_usd=format(quote.asset_price_usd.normalize(), "f"), expires_at=quote.expires_at
            )
            if show_payment and quote is not None
            else None,
            note=invoice.note,
            return_url=invoice.return_url,
            success_url=invoice.success_url,
            expires_at=invoice.expires_at,
            underpaid_open_until=invoice.underpaid_open_until,
            payment_uri=self.payment_uri_builder.build_payment_uri(
                chain=chain,
                asset=payment_asset,
                deposit_address=InvoiceFactsService().require_deposit_address(invoice),
                amount=remaining,
                note=invoice.note,
            )
            if chain is not None and payment_asset is not None and remaining is not None
            else None,
            payments=self.present_public_payments(snapshot),
            sweeps=self.invoice_movements_presenter.present_sweeps(snapshot),
            refunds=self.invoice_movements_presenter.present_refunds(snapshot, hide_superseded_failures=True),
            refund_offer=self.refund_offer_presenter.present_refund_offer(snapshot),
            stray_payments=self.stray_payment_presenter.present_stray_payments(snapshot),
            is_payment_seen=self.is_payment_on_its_way(snapshot),
            confirmations=monero_confirmations[0] if monero_confirmations is not None else None,
            required_confirmations=monero_confirmations[1] if monero_confirmations is not None else None,
            seller_support_contact=self.present_seller_support_contact(snapshot.seller_support_contact),
            created_at=invoice.created_at,
            updated_at=invoice.updated_at,
            closed_at=invoice.closed_at,
        )

    def is_payment_on_its_way(self, snapshot: InvoiceSnapshot) -> bool:
        """Also money that no transaction explains (a contract sent it): it shows in the balance alone."""
        invoice = snapshot.invoice
        return invoice.closed_at is None and (
            invoice.latest_gross_base_units > invoice.received_base_units
            or any(not payment.final for payment in snapshot.payments)
            or any(
                MoneroPaymentRules().is_seen_by_payer(monero_payment, now=datetime.now(UTC))
                for monero_payment in snapshot.monero_payments
            )
        )

    def present_account_invoice(self, snapshot: InvoiceSnapshot) -> InvoiceAccountResponse:
        """The public view's fields, each named, then the account's own: every field of both views is required, so one
        added to the public view and left out here is a type error, not a silent default on the account view and its
        webhooks."""
        invoice = snapshot.invoice
        public_invoice_response = self.present_public_invoice(snapshot)
        return InvoiceAccountResponse(
            id=public_invoice_response.id,
            url=public_invoice_response.url,
            status=public_invoice_response.status,
            is_partial_payment_accepted=public_invoice_response.is_partial_payment_accepted,
            has_late_payment=public_invoice_response.has_late_payment,
            is_sweep_blocked=public_invoice_response.is_sweep_blocked,
            chain=public_invoice_response.chain,
            asset=public_invoice_response.asset,
            payment_options=public_invoice_response.payment_options,
            deposit_address=public_invoice_response.deposit_address,
            amount_due=public_invoice_response.amount_due,
            amount_received=public_invoice_response.amount_received,
            amount_remaining=public_invoice_response.amount_remaining,
            price=public_invoice_response.price,
            estimated_value=public_invoice_response.estimated_value,
            quote=public_invoice_response.quote,
            note=public_invoice_response.note,
            return_url=public_invoice_response.return_url,
            success_url=public_invoice_response.success_url,
            expires_at=public_invoice_response.expires_at,
            underpaid_open_until=public_invoice_response.underpaid_open_until,
            payment_uri=public_invoice_response.payment_uri,
            payments=public_invoice_response.payments,
            sweeps=public_invoice_response.sweeps,
            # The account sees every refund attempt, the replaced failures too.
            refunds=self.invoice_movements_presenter.present_refunds(snapshot, hide_superseded_failures=False),
            refund_offer=public_invoice_response.refund_offer,
            stray_payments=public_invoice_response.stray_payments,
            is_payment_seen=public_invoice_response.is_payment_seen,
            confirmations=public_invoice_response.confirmations,
            required_confirmations=public_invoice_response.required_confirmations,
            seller_support_contact=public_invoice_response.seller_support_contact,
            created_at=public_invoice_response.created_at,
            updated_at=public_invoice_response.updated_at,
            closed_at=public_invoice_response.closed_at,
            destination_address=invoice.destination_address,
            order_id=invoice.order_id,
            metadata=invoice.private_metadata,
            underpayment_tolerance_percent=format(invoice.accuracy_percent.normalize(), "f"),
            payment_link_id=invoice.payment_link_id,
            schedule_id=invoice.invoice_schedule_id,
            schedule_period_start=invoice.invoice_schedule_period_start,
            paid_at=invoice.paid_at,
            callback_url=invoice.callback_url,
            replaces_invoice_id=invoice.refreshed_from_invoice_id,
            replaced_by_invoice_id=invoice.refreshed_into_invoice_id,
        )

    def present_payment_options(self, snapshot: InvoiceSnapshot) -> list[PaymentOption]:
        """Every coin on every offered chain with what it would ask now, for an awaiting fiat invoice; empty once the
        coin is picked, for a crypto invoice, and (per chain) without an answering feed."""
        invoice = snapshot.invoice
        if (
            invoice.status != InvoiceStatus.AWAITING_ASSET
            or invoice.fiat_currency is None
            or invoice.fiat_amount is None
        ):
            return []
        return self.payment_option_presenter.present_payment_options(
            snapshot.offered_chains,
            offered_assets_by_chain={
                chain_key: asset_symbols
                for chain_key, asset_symbols in InvoiceFactsService().get_offered_assets_by_chain(invoice).items()
                if chain_key in snapshot.offered_chains
            },
            prices_by_chain=snapshot.option_prices_by_chain,
            fiat_amount=invoice.fiat_amount,
            fiat_currency=invoice.fiat_currency,
        )

    def format_optional_base_units(self, base_units: int | None, *, asset: AssetConfiguration | None) -> str | None:
        """``format_base_units`` in the asset's decimals, or None without an asset or an amount."""
        if asset is None or base_units is None:
            return None
        return self.decimal_amount_formatter.format_base_units(base_units, decimals=asset.decimals)

    def present_public_payments(self, snapshot: InvoiceSnapshot) -> list[InvoicePublicPayment]:
        """The invoice's payments in its asset, then a Monero invoice's credited outputs; none until a coin is picked."""
        asset = snapshot.asset
        if asset is None:
            return []
        return [
            InvoicePublicPayment(
                transaction_hash=payment.transaction_hash,
                from_address=payment.sender,
                amount=self.decimal_amount_formatter.format_base_units(
                    payment.amount_base_units, decimals=asset.decimals
                ),
                block_number=payment.block_number,
                is_final=payment.final,
            )
            for payment in snapshot.payments
        ] + self.monero_invoice_presenter.present_monero_payments(snapshot, asset=asset)

    def present_seller_support_contact(
        self, contact: SellerSupportContact | None
    ) -> InvoiceSellerSupportContact | None:
        if contact is None:
            return None
        return InvoiceSellerSupportContact(kind=contact.kind, display_text=contact.display_text, href=contact.href)
