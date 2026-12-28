from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.invoices.enums import StrayRefundHandling
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import InvoicePublicStrayPayment
from app.payments.invoices.refund_eligibility_service import RefundEligibilityService
from app.payments.invoices.refundable_amounts_service import RefundableAmountsService
from app.payments.invoices.tables import InvoiceStrayPayment
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class StrayPaymentPresenter:
    """Shows the money an invoice got in coins it did not ask for, and what becomes of it."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.refundable_amounts_service = RefundableAmountsService()
        self.refund_eligibility_service = RefundEligibilityService()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def decide_refund_handling(
        self, stray_payment: InvoiceStrayPayment, *, snapshot: InvoiceSnapshot, sender_total_base_units: int
    ) -> StrayRefundHandling:
        """The same rules as an overpay's excess: back by itself only on an invoice paying
        the operator, to a plain-account sender, when what that sender sent in the asset is worth the minimum refund."""
        if not snapshot.float_refunds_allowed:
            return StrayRefundHandling.RECEIVER_SETTLES
        sender_has_code = any(
            row.sender_has_code for row in snapshot.stray_payments if row.sender == stray_payment.sender
        )
        if stray_payment.sender is None or sender_has_code:
            return StrayRefundHandling.OWNER_SETTLES
        asset = (
            self.chain_facts_service.find_asset(snapshot.chain, symbol=stray_payment.asset_symbol)
            if snapshot.chain is not None
            else None
        )
        if not self.refund_eligibility_service.has_usd_price(asset, snapshot=snapshot):
            # No price, no verdict of our own: the watcher's is the one that stands.
            return (
                StrayRefundHandling.BELOW_MINIMUM
                if self.was_decided_without_refund(stray_payment, snapshot=snapshot)
                else StrayRefundHandling.AUTOMATIC
            )
        if not self.refund_eligibility_service.is_asset_amount_at_least_minimum(
            sender_total_base_units, asset=asset, snapshot=snapshot
        ):
            return StrayRefundHandling.BELOW_MINIMUM
        return StrayRefundHandling.AUTOMATIC

    def was_decided_without_refund(self, stray_payment: InvoiceStrayPayment, *, snapshot: InvoiceSnapshot) -> bool:
        """The watcher said below the minimum only if it decided (nothing deferred, every row final) and sent nothing
        back (2026-10-12)."""
        return (
            snapshot.invoice.automatic_refund_deferred_since is None
            and all(
                row.final
                for row in snapshot.stray_payments
                if row.sender == stray_payment.sender and row.asset_symbol == stray_payment.asset_symbol
            )
            and not any(
                operation.recipient_address == stray_payment.sender
                for operation in self.refundable_amounts_service.list_refunds_in_asset(
                    snapshot.operations, asset_symbol=stray_payment.asset_symbol
                )
            )
        )

    def present_stray_payments(self, snapshot: InvoiceSnapshot) -> list[InvoicePublicStrayPayment]:
        """Each stray row, ``is_swept`` once the finalized sweeps in its asset cover it and everything before it, and what
        becomes of it (``refund_handling``); none on a chain that is switched off, whose decimals are unknown."""
        if snapshot.chain is None:
            return []
        total_by_sender_and_symbol: dict[tuple[str | None, str], int] = {}
        for stray_payment in snapshot.stray_payments:
            key = (stray_payment.sender, stray_payment.asset_symbol)
            total_by_sender_and_symbol[key] = total_by_sender_and_symbol.get(key, 0) + stray_payment.amount_base_units
        swept_by_token: dict[str | None, int] = {}
        for event in snapshot.sweep_events:
            swept_by_token[event.token_address] = swept_by_token.get(event.token_address, 0) + event.amount_base_units
        running_total_by_symbol: dict[str, int] = {}
        views: list[InvoicePublicStrayPayment] = []
        for stray_payment in snapshot.stray_payments:
            asset = self.chain_facts_service.find_asset(snapshot.chain, symbol=stray_payment.asset_symbol)
            if asset is None:
                continue
            running_total = running_total_by_symbol.get(asset.symbol, 0) + stray_payment.amount_base_units
            running_total_by_symbol[asset.symbol] = running_total
            views.append(
                InvoicePublicStrayPayment(
                    asset_symbol=asset.symbol,
                    amount=self.decimal_amount_formatter.format_base_units(
                        stray_payment.amount_base_units, decimals=asset.decimals
                    ),
                    from_address=stray_payment.sender,
                    transaction_hash=stray_payment.transaction_hash,
                    block_number=stray_payment.block_number,
                    is_final=stray_payment.final,
                    is_swept=swept_by_token.get(asset.token_address, 0) >= running_total,
                    refund_handling=self.decide_refund_handling(
                        stray_payment,
                        snapshot=snapshot,
                        sender_total_base_units=total_by_sender_and_symbol[
                            (stray_payment.sender, stray_payment.asset_symbol)
                        ],
                    ),
                )
            )
        return views
