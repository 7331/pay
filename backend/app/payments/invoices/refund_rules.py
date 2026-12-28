"""What may go back to an invoice's payers from the operator float, to whom, and why not. All of it follows from the
invoice's snapshot: ``service.py`` locks, records and logs."""

from datetime import UTC, datetime
from decimal import Decimal

from app.infrastructure.evm_rpc_api.endpoint import ZERO_ADDRESS
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.accounting_service import InvoiceAccountingService, RefundableSplit, SenderRefundable
from app.payments.invoices.configuration import InvoiceConfigurationReader, InvoiceSettings
from app.payments.invoices.enums import (
    REFUNDABLE_STATUSES,
    InvoiceStatus,
    RefundUnavailableReason,
    StrayRefundHandling,
)
from app.payments.invoices.models import InvoiceRefundOffer, InvoiceSnapshot, RefundOfferSender
from app.payments.invoices.tables import Invoice, InvoiceStrayPayment
from app.payments.price_quotes.models import ChainPrices
from app.payments.settlements.enums import ACTIVE_STATUSES, OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class RefundRules:
    # Whether an invoice's money may go back at all

    def pays_the_operator(self, invoice: Invoice, *, invoice_settings: InvoiceSettings) -> bool:
        """Whether the invoice is one of the operator's own accounts' (``PAY_OPERATOR_ACCOUNT_IDS``) and its money goes to
        the operator's own address (``PAY_DEFAULT_DESTINATION_ADDRESS``). Only then may the operator float refund anything
        on it: a float refund on top of a sweep to someone else's address would be free money from the float, and an
        invoice anyone else made to the operator's address would let them spend the float's gas on refund after refund.
        Every refund path checks this."""
        return (
            invoice.account_id is not None
            and invoice.account_id in InvoiceConfigurationReader().list_operator_account_ids(invoice_settings)
            and bool(invoice_settings.default_destination_address)
            and invoice.destination_address == invoice_settings.default_destination_address
        )

    def is_underpaid_within_payment_window(self, invoice: Invoice, *, now: datetime) -> bool:
        """An underpaid amount can be asked back only after ``expires_at``: a refund closes
        the invoice, so before that anyone could drain the float or close a payer's open invoice."""
        return invoice.status == InvoiceStatus.UNDERPAID and invoice.expires_at is not None and now < invoice.expires_at

    def is_refund_under_way(self, operations: list[OperationValue], *, asset_symbol: str | None) -> bool:
        return any(
            operation.status in ACTIVE_STATUSES
            for operation in self.list_refunds_in_asset(operations, asset_symbol=asset_symbol)
        )

    def is_worth_refunding(
        self, base_units: int, *, asset: AssetConfiguration, prices: ChainPrices, minimum_refund_usd: Decimal
    ) -> bool:
        """At least the minimum refund. Callers settle a snapshot without prices first: that means "decide later", never
        "below the minimum" (2026-10-12)."""
        return (
            InvoiceAccountingService().convert_to_whole_units(base_units, decimals=asset.decimals)
            * prices.asset_prices_usd[asset.symbol]
            >= minimum_refund_usd
        )

    # What each sender may get back, in the invoice's own coin and in every stray one, less the refunds that moved or may
    # still move

    def list_refunds_in_asset(
        self, operations: list[OperationValue], *, asset_symbol: str | None
    ) -> list[OperationValue]:
        """Refunds in one asset. The invoice's own refunds are those in its asset; a stray payment sent back is in
        another one, and its base units must never mix into the invoice's (INC-001, 2026-10-11)."""
        return [
            operation
            for operation in operations
            if operation.kind == OperationKind.REFUND and operation.asset_symbol == asset_symbol
        ]

    def sum_refunds_by_sender(self, operations: list[OperationValue], *, asset_symbol: str | None) -> dict[str, int]:
        """Refunds in the asset that moved or may still move money, per recipient."""
        totals: dict[str, int] = {}
        for operation in self.list_refunds_in_asset(operations, asset_symbol=asset_symbol):
            # Only a proven failure (a reverted receipt) frees the amount; needs_owner keeps it reserved.
            if operation.status == OperationStatus.FAILED:
                continue
            if operation.recipient_address is None or operation.amount_base_units is None:
                raise ValueError(f"refund {operation.operation_id} lacks its recipient or amount")
            totals[operation.recipient_address] = (
                totals.get(operation.recipient_address, 0) + operation.amount_base_units
            )
        return totals

    def compute_refundable_split(self, snapshot: InvoiceSnapshot) -> RefundableSplit:
        invoice = snapshot.invoice
        match invoice.status:
            case InvoiceStatus.OVERPAID:
                filled = invoice.received_base_units - invoice.excess_base_units
            case InvoiceStatus.UNDERPAID:
                filled = 0
            case _:
                filled = invoice.received_base_units
        return InvoiceAccountingService().split_refundable(
            [payment for payment in snapshot.payments if payment.final],
            received_base_units=invoice.received_base_units,
            filled_base_units=filled,
            refunded_by_sender=self.sum_refunds_by_sender(snapshot.operations, asset_symbol=invoice.asset_symbol),
        )

    def list_offerable_senders(self, snapshot: InvoiceSnapshot) -> list[SenderRefundable]:
        """The senders with money to get back who can sign for it; an address with contract code cannot."""
        return [
            sender
            for sender in self.compute_refundable_split(snapshot).senders
            if sender.refundable_base_units > 0 and not sender.sender_has_code
        ]

    def compute_stray_refundables(self, snapshot: InvoiceSnapshot) -> list[tuple[AssetConfiguration, SenderRefundable]]:
        """Per known sender and coin, final stray rows only; money no transaction explains has no sender to send it back
        to."""
        if snapshot.chain is None:
            return []
        final_by_sender_and_symbol: dict[tuple[str, str], int] = {}
        senders_with_code: set[str] = set()
        for stray_payment in snapshot.stray_payments:
            if not stray_payment.final or stray_payment.sender is None:
                continue
            key = (stray_payment.sender, stray_payment.asset_symbol)
            final_by_sender_and_symbol[key] = final_by_sender_and_symbol.get(key, 0) + stray_payment.amount_base_units
            if stray_payment.sender_has_code:
                senders_with_code.add(stray_payment.sender)
        refundables: list[tuple[AssetConfiguration, SenderRefundable]] = []
        for (sender, asset_symbol), amount in final_by_sender_and_symbol.items():
            if (asset := ChainFactsService().find_asset(snapshot.chain, symbol=asset_symbol)) is None:
                continue
            refunded = self.sum_refunds_by_sender(snapshot.operations, asset_symbol=asset_symbol).get(sender, 0)
            refundable = SenderRefundable(
                sender=sender,
                sender_has_code=sender in senders_with_code,
                refundable_base_units=max(0, amount - refunded),
            )
            refundables.append((asset, refundable))
        return refundables

    # The refunds sent without anyone asking, once the money is final. A mint's 0x0 sender is the owner's to settle; rows
    # stored before 2026-10-13 say it has no code.

    def can_refund_automatically(self, refundable: SenderRefundable) -> bool:
        return (
            refundable.refundable_base_units > 0
            and not refundable.sender_has_code
            and refundable.sender != ZERO_ADDRESS
        )

    def list_automatic_overpay_refunds(
        self, snapshot: InvoiceSnapshot
    ) -> tuple[list[tuple[AssetConfiguration, SenderRefundable]], set[str]]:
        """The excess to send back per sender, and the coins whose decision waits for a price. A sender who already had a
        refund gets no second automatic one, so a refund that keeps failing cannot burn gas in a loop."""
        if (asset := snapshot.asset) is None:
            return [], set()
        senders_refunded_before = {
            operation.recipient_address
            for operation in self.list_refunds_in_asset(snapshot.operations, asset_symbol=snapshot.invoice.asset_symbol)
        }
        candidates = [
            sender
            for sender in self.compute_refundable_split(snapshot).senders
            if self.can_refund_automatically(sender) and sender.sender not in senders_refunded_before
        ]
        if not candidates:
            return [], set()
        if (prices := snapshot.prices) is None:
            return [], {asset.symbol}
        return [
            (asset, sender)
            for sender in candidates
            if self.is_worth_refunding(
                sender.refundable_base_units,
                asset=asset,
                prices=prices,
                minimum_refund_usd=snapshot.minimum_refund_usd,
            )
        ], set()

    def list_automatic_stray_refunds(
        self, snapshot: InvoiceSnapshot
    ) -> tuple[list[tuple[AssetConfiguration, SenderRefundable]], set[str]]:
        """The stray money to send back per sender and coin, and the coins whose decision waits for a price. A sender with
        a refund in that coin that is not final gets no new one, so a refund that keeps failing cannot burn gas in a
        loop."""
        refunds: list[tuple[AssetConfiguration, SenderRefundable]] = []
        deferred_asset_symbols: set[str] = set()
        for asset, refundable in self.compute_stray_refundables(snapshot):
            if not self.can_refund_automatically(refundable) or any(
                operation.recipient_address == refundable.sender and operation.status != OperationStatus.FINAL
                for operation in self.list_refunds_in_asset(snapshot.operations, asset_symbol=asset.symbol)
            ):
                continue
            if snapshot.prices is None:
                deferred_asset_symbols.add(asset.symbol)
            elif self.is_worth_refunding(
                refundable.refundable_base_units,
                asset=asset,
                prices=snapshot.prices,
                minimum_refund_usd=snapshot.minimum_refund_usd,
            ):
                refunds.append((asset, refundable))
        return refunds, deferred_asset_symbols

    # What the invoice shows about it

    def present_refund_offer(self, snapshot: InvoiceSnapshot) -> InvoiceRefundOffer:
        """Available senders, or the reason none is."""
        if (asset := snapshot.asset) is None:
            return self.present_unavailable_offer(RefundUnavailableReason.NOT_OVERPAID)
        if (blocking_reason := self.find_blocking_reason(snapshot)) is not None:
            return self.present_unavailable_offer(blocking_reason)
        if not (offerable_senders := self.list_offerable_senders(snapshot)):
            return self.present_unavailable_offer(self.find_reason_without_sender(snapshot))
        if (prices := snapshot.prices) is None:
            # Without a price the minimum is unknown, not missed (2026-10-13).
            return self.present_unavailable_offer(RefundUnavailableReason.PRICE_UNAVAILABLE)
        above_minimum = [
            sender
            for sender in offerable_senders
            if self.is_worth_refunding(
                sender.refundable_base_units,
                asset=asset,
                prices=prices,
                minimum_refund_usd=snapshot.minimum_refund_usd,
            )
        ]
        if not above_minimum:
            return self.present_unavailable_offer(RefundUnavailableReason.BELOW_MINIMUM)
        return InvoiceRefundOffer(
            is_available=True,
            unavailable_reason=None,
            senders=[
                RefundOfferSender(
                    from_address=sender.sender,
                    amount=DecimalAmountFormatter().format_base_units(
                        sender.refundable_base_units, decimals=asset.decimals
                    ),
                )
                for sender in above_minimum
            ],
        )

    def present_unavailable_offer(self, reason: RefundUnavailableReason) -> InvoiceRefundOffer:
        return InvoiceRefundOffer(is_available=False, unavailable_reason=reason, senders=[])

    def find_blocking_reason(self, snapshot: InvoiceSnapshot) -> RefundUnavailableReason | None:
        """Why no refund is offered before any sender is weighed, or None."""
        invoice = snapshot.invoice
        if invoice.status not in REFUNDABLE_STATUSES:
            return RefundUnavailableReason.NOT_OVERPAID
        if not snapshot.float_refunds_allowed:
            return RefundUnavailableReason.RECEIVER_SETTLES
        if self.is_underpaid_within_payment_window(invoice, now=datetime.now(UTC)):
            return RefundUnavailableReason.PAYMENT_WINDOW_OPEN
        if self.is_refund_under_way(snapshot.operations, asset_symbol=invoice.asset_symbol):
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        if invoice.status == InvoiceStatus.OVERPAID and invoice.automatic_refund_deferred_since is not None:
            # The excess goes back by itself once a price is readable (2026-10-12).
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        return None

    def find_reason_without_sender(self, snapshot: InvoiceSnapshot) -> RefundUnavailableReason:
        """Why ``list_offerable_senders`` found nobody."""
        split = self.compute_refundable_split(snapshot)
        if any(sender.refundable_base_units > 0 for sender in split.senders):
            return RefundUnavailableReason.CONTRACT_SENDER
        refunds = self.list_refunds_in_asset(snapshot.operations, asset_symbol=snapshot.invoice.asset_symbol)
        if any(operation.status == OperationStatus.FINAL for operation in refunds):
            return RefundUnavailableReason.ALREADY_REFUNDED
        if split.unknown_sender_base_units > 0:
            return RefundUnavailableReason.UNKNOWN_SENDER
        if any(operation.status == OperationStatus.NEEDS_OWNER for operation in refunds):
            # The owner is still to settle it, and its amount stays reserved until then.
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        return RefundUnavailableReason.NOT_OVERPAID

    def decide_stray_refund_handling(
        self, stray_payment: InvoiceStrayPayment, *, asset: AssetConfiguration, snapshot: InvoiceSnapshot
    ) -> StrayRefundHandling:
        """The same rules as an overpay's excess: back by itself only on an invoice paying
        the operator, to a plain-account sender, when what that sender sent in the asset is worth the minimum refund."""
        if not snapshot.float_refunds_allowed:
            return StrayRefundHandling.RECEIVER_SETTLES
        rows_of_sender = [row for row in snapshot.stray_payments if row.sender == stray_payment.sender]
        if stray_payment.sender is None or any(row.sender_has_code for row in rows_of_sender):
            return StrayRefundHandling.OWNER_SETTLES
        if snapshot.prices is None:
            # No price, no verdict of our own: the watcher's is the one that stands.
            return (
                StrayRefundHandling.BELOW_MINIMUM
                if self.was_decided_without_refund(stray_payment, snapshot=snapshot)
                else StrayRefundHandling.AUTOMATIC
            )
        sender_total_base_units = sum(
            row.amount_base_units for row in rows_of_sender if row.asset_symbol == stray_payment.asset_symbol
        )
        if not self.is_worth_refunding(
            sender_total_base_units,
            asset=asset,
            prices=snapshot.prices,
            minimum_refund_usd=snapshot.minimum_refund_usd,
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
                for operation in self.list_refunds_in_asset(
                    snapshot.operations, asset_symbol=stray_payment.asset_symbol
                )
            )
        )
