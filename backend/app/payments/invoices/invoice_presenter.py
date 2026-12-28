"""Invoice rows to the Invoice resource, as the payer and as the account see it; the API and the account events both read
it here."""

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote as quote_url_text

from app.payments.accounts.models import SellerSupportContact
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    EVMChainConfiguration,
    MoneroChainConfiguration,
)
from app.payments.invoices.accounting_service import InvoiceAccountingService
from app.payments.invoices.enums import InvoiceStatus, InvoiceSweepStatus
from app.payments.invoices.invoice_rules import InvoiceRules
from app.payments.invoices.models import (
    EstimatedValue,
    InvoiceAccountResponse,
    InvoicePrice,
    InvoicePublicPayment,
    InvoicePublicResponse,
    InvoicePublicStrayPayment,
    InvoiceQuote,
    InvoiceRefund,
    InvoiceSellerSupportContact,
    InvoiceSnapshot,
    InvoiceSweep,
    PaymentOption,
)
from app.payments.invoices.refund_rules import RefundRules
from app.payments.price_quotes.models import ChainPrices
from app.payments.price_quotes.quote_facts_service import QuoteFactsService
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

CENT = Decimal("0.01")


class InvoicePresenter:
    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.chain_presenter = ChainPresenter()
        self.operation_facts_service = OperationFactsService()
        self.invoice_accounting_service = InvoiceAccountingService()
        self.invoice_rules = InvoiceRules()
        self.refund_rules = RefundRules()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def present_public_invoice(self, snapshot: InvoiceSnapshot) -> InvoicePublicResponse:
        invoice = snapshot.invoice
        chain = snapshot.chain
        # Nothing about the payment shows before the payer's pick.
        asset = snapshot.asset if invoice.status != InvoiceStatus.AWAITING_ASSET else None
        amount_due, remaining = self.invoice_accounting_service.compute_amount_due_and_remaining(snapshot)
        quote = snapshot.latest_quote
        confirmations, required_confirmations = (
            self.find_monero_confirmations(snapshot) if asset is not None else (None, None)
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
            asset=self.chain_presenter.present_asset(asset) if asset is not None else None,
            payment_options=self.present_invoice_payment_options(snapshot),
            deposit_address=invoice.deposit_address if asset is not None else None,
            amount_due=self.format_optional_base_units(amount_due, asset=asset),
            amount_received=self.format_optional_base_units(invoice.received_base_units, asset=asset),
            amount_remaining=self.format_optional_base_units(remaining, asset=asset),
            price=self.present_price(snapshot),
            estimated_value=self.present_estimated_value(snapshot, amount_due_base_units=amount_due),
            quote=InvoiceQuote(
                asset_price_usd=self.decimal_amount_formatter.format_decimal_text(quote.asset_price_usd),
                expires_at=quote.expires_at,
            )
            if asset is not None and quote is not None
            else None,
            note=invoice.note,
            return_url=invoice.return_url,
            success_url=invoice.success_url,
            expires_at=invoice.expires_at,
            underpaid_open_until=invoice.underpaid_open_until,
            payment_uri=self.build_payment_uri(
                chain=chain,
                asset=asset,
                deposit_address=self.invoice_rules.require_deposit_address(invoice),
                amount=remaining,
                note=invoice.note,
            )
            if chain is not None and asset is not None and remaining is not None
            else None,
            payments=self.present_public_payments(snapshot),
            sweeps=self.present_sweeps(snapshot),
            refunds=self.present_refunds(snapshot, hide_superseded_failures=True),
            refund_offer=self.refund_rules.present_refund_offer(snapshot),
            stray_payments=self.present_stray_payments(snapshot),
            is_payment_seen=self.is_payment_on_its_way(snapshot),
            confirmations=confirmations,
            required_confirmations=required_confirmations,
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
                self.invoice_rules.is_seen_by_payer(monero_payment, now=datetime.now(UTC))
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
            refunds=self.present_refunds(snapshot, hide_superseded_failures=False),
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
            underpayment_tolerance_percent=self.decimal_amount_formatter.format_decimal_text(invoice.accuracy_percent),
            payment_link_id=invoice.payment_link_id,
            schedule_id=invoice.invoice_schedule_id,
            schedule_period_start=invoice.invoice_schedule_period_start,
            paid_at=invoice.paid_at,
            callback_url=invoice.callback_url,
            replaces_invoice_id=invoice.refreshed_from_invoice_id,
            replaced_by_invoice_id=invoice.refreshed_into_invoice_id,
        )

    def format_optional_base_units(self, base_units: int | None, *, asset: AssetConfiguration | None) -> str | None:
        """``format_base_units`` in the asset's decimals, or None without an asset or an amount."""
        if asset is None or base_units is None:
            return None
        return self.decimal_amount_formatter.format_base_units(base_units, decimals=asset.decimals)

    def present_seller_support_contact(
        self, contact: SellerSupportContact | None
    ) -> InvoiceSellerSupportContact | None:
        if contact is None:
            return None
        return InvoiceSellerSupportContact(kind=contact.kind, display_text=contact.display_text, href=contact.href)

    # What it asks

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
        if (asset := snapshot.asset) is None or invoice.crypto_amount_base_units is None:
            return InvoicePrice(amount=None, currency=invoice.asset_symbol or "")
        return InvoicePrice(
            amount=self.decimal_amount_formatter.format_base_units(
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
        if prices is None or (asset := snapshot.asset) is None or amount_due_base_units is None:
            return EstimatedValue(usd=None, eur=None)
        usd_value = (
            self.invoice_accounting_service.convert_to_whole_units(amount_due_base_units, decimals=asset.decimals)
            * prices.asset_prices_usd[asset.symbol]
        )
        return EstimatedValue(
            usd=str(usd_value.quantize(CENT, ROUND_HALF_UP)),
            eur=str((usd_value / prices.eur_price_usd).quantize(CENT, ROUND_HALF_UP)),
        )

    def present_invoice_payment_options(self, snapshot: InvoiceSnapshot) -> list[PaymentOption]:
        """Every coin on every offered chain with what it would ask now, for an awaiting fiat invoice; empty once the
        coin is picked, for a crypto invoice, and (per chain) without an answering feed."""
        invoice = snapshot.invoice
        if (
            invoice.status != InvoiceStatus.AWAITING_ASSET
            or invoice.fiat_currency is None
            or invoice.fiat_amount is None
        ):
            return []
        return self.present_payment_options(
            snapshot.offered_chains,
            offered_assets_by_chain={
                chain_key: asset_symbols
                for chain_key, asset_symbols in self.invoice_rules.get_offered_assets_by_chain(invoice).items()
                if chain_key in snapshot.offered_chains
            },
            prices_by_chain=snapshot.option_prices_by_chain,
            fiat_amount=invoice.fiat_amount,
            fiat_currency=invoice.fiat_currency,
        )

    def present_payment_options(
        self,
        chains_by_key: dict[str, ChainConfiguration],
        *,
        offered_assets_by_chain: dict[str, list[str]],
        prices_by_chain: dict[str, ChainPrices],
        fiat_amount: Decimal,
        fiat_currency: str,
    ) -> list[PaymentOption]:
        """One option per offered coin of each chain, in the maker's order, each with its estimate; also a quantity link's.
        ``prices_by_chain`` lacks a chain whose prices could not be read: its options have no amount."""
        return [
            PaymentOption(
                chain=self.chain_presenter.present_chain(chains_by_key[chain_key]),
                asset=self.chain_presenter.present_asset(asset),
                amount=self.estimate_fiat_amount(
                    fiat_amount, fiat_currency=fiat_currency, asset=asset, prices=prices_by_chain.get(chain_key)
                ),
            )
            for chain_key, asset_symbols in offered_assets_by_chain.items()
            for asset_symbol in asset_symbols
            if (asset := self.chain_facts_service.find_asset(chains_by_key[chain_key], symbol=asset_symbol)) is not None
        ]

    def estimate_fiat_amount(
        self, fiat_amount: Decimal, *, fiat_currency: str, asset: AssetConfiguration, prices: ChainPrices | None
    ) -> str | None:
        """The coin's amount for ``fiat_amount`` at the live feed price, rounded as a quote is; None without a price."""
        if prices is None or (price_usd := prices.asset_prices_usd.get(asset.symbol)) is None or price_usd <= 0:
            return None
        fiat_price_usd = QuoteFactsService().get_fiat_price_usd(prices, fiat_currency=fiat_currency)
        amount_base_units = BaseUnitConverter().ceil_to_base_units(
            fiat_amount * fiat_price_usd / price_usd,
            decimals=asset.decimals,
            quote_decimals=asset.quote_decimals,
        )
        return self.decimal_amount_formatter.format_base_units(amount_base_units, decimals=asset.decimals)

    def build_payment_uri(
        self, *, chain: ChainConfiguration, asset: AssetConfiguration, deposit_address: str, amount: int, note: str
    ) -> str:
        """EIP-681: a native ``value`` or a token ``transfer``; a Monero URI on a Monero chain."""
        match chain:
            case MoneroChainConfiguration():
                return self.build_monero_payment_uri(
                    subaddress=deposit_address, asset=asset, amount_piconero=amount, note=note
                )
            case EVMChainConfiguration():
                if asset.token_address is None:
                    value = self.decimal_amount_formatter.to_scientific_text(amount)
                    return f"ethereum:{deposit_address}@{chain.chain_id}?value={value}"
                return f"ethereum:{asset.token_address}@{chain.chain_id}/transfer?address={deposit_address}&uint256={amount}"
            case _:
                raise NotImplementedError(f"no payment URI for a {chain.kind} chain")

    def build_monero_payment_uri(
        self, *, subaddress: str, asset: AssetConfiguration, amount_piconero: int, note: str
    ) -> str:
        """``monero:<subaddress>?tx_amount=<XMR>&tx_description=<note>``: the amount in decimal XMR,
        trailing zeros trimmed, the note URL-encoded, each left out when empty, as wallet2's ``make_uri`` writes it
        (https://github.com/monero-project/monero/wiki/URI-Formatting; src/wallet/wallet2.cpp ``make_uri``)."""
        query_parameters: list[str] = []
        if amount_piconero > 0:
            query_parameters.append(
                f"tx_amount={self.decimal_amount_formatter.format_base_units(amount_piconero, decimals=asset.decimals)}"
            )
        if note:
            query_parameters.append(f"tx_description={quote_url_text(note, safe='')}")
        return f"monero:{subaddress}" + (f"?{'&'.join(query_parameters)}" if query_parameters else "")

    # What came in

    def present_public_payments(self, snapshot: InvoiceSnapshot) -> list[InvoicePublicPayment]:
        """The invoice's payments in its asset, then a Monero invoice's credited outputs; none until a coin is picked."""
        if (asset := snapshot.asset) is None:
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
        ] + self.present_monero_payments(snapshot, asset=asset)

    def find_monero_confirmations(self, snapshot: InvoiceSnapshot) -> tuple[int, int] | tuple[None, None]:
        """(confirmations, required confirmations) of a Monero invoice's newest credited payment, the one the invoice
        waits on (every older one is at least as deep), at the confirmed tip the watcher last stored
        (``latest_reading_block_number``, the tip final counting reads); 0 while nothing is credited. None on an EVM
        invoice."""
        match snapshot.chain:
            case MoneroChainConfiguration() as chain:
                confirmations = min(
                    (
                        self.invoice_rules.count_confirmations(
                            monero_payment, tip_height=snapshot.invoice.latest_reading_block_number
                        )
                        for monero_payment in snapshot.monero_payments
                        if self.invoice_rules.is_credited(monero_payment)
                    ),
                    default=0,
                )
                return confirmations, self.invoice_rules.get_invoice_confirmations_final(snapshot.invoice, chain=chain)
            case _:
                return None, None

    def present_monero_payments(
        self, snapshot: InvoiceSnapshot, *, asset: AssetConfiguration
    ) -> list[InvoicePublicPayment]:
        """A Monero invoice's credited outputs as payments: the txid, no sender (ring signatures hide it), the height, and
        ``is_final`` once counted at final. Pool and held outputs are not payments yet."""
        match snapshot.chain:
            case MoneroChainConfiguration() as chain:
                return [
                    InvoicePublicPayment(
                        transaction_hash=monero_payment.txid,
                        from_address=None,
                        amount=self.decimal_amount_formatter.format_base_units(
                            monero_payment.amount_piconero, decimals=asset.decimals
                        ),
                        block_number=monero_payment.block_height,
                        is_final=self.invoice_rules.is_counted_at_final(
                            monero_payment,
                            invoice=snapshot.invoice,
                            chain=chain,
                        ),
                    )
                    for monero_payment in snapshot.monero_payments
                    if self.invoice_rules.is_credited(monero_payment) and monero_payment.block_height is not None
                ]
            case _:
                return []

    def present_stray_payments(self, snapshot: InvoiceSnapshot) -> list[InvoicePublicStrayPayment]:
        """Each stray row, ``is_swept`` once the finalized sweeps in its asset cover it and everything before it, and what
        becomes of it (``refund_handling``); none on a chain that is switched off, whose decimals are unknown."""
        if snapshot.chain is None:
            return []
        swept = self.invoice_rules.sum_swept(snapshot.sweep_events)
        running_total_by_symbol: dict[str, int] = {}
        views: list[InvoicePublicStrayPayment] = []
        for stray_payment in snapshot.stray_payments:
            if (
                asset := self.chain_facts_service.find_asset(snapshot.chain, symbol=stray_payment.asset_symbol)
            ) is None:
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
                    is_swept=swept.get(
                        (self.invoice_rules.require_deposit_address(snapshot.invoice), asset.token_address), 0
                    )
                    >= running_total,
                    refund_handling=self.refund_rules.decide_stray_refund_handling(
                        stray_payment, asset=asset, snapshot=snapshot
                    ),
                )
            )
        return views

    # What left the deposit or went back to a payer

    def present_sweeps(self, snapshot: InvoiceSnapshot) -> list[InvoiceSweep]:
        """Every final sweep in every asset (a stray coin's too, INC-001), then the gateway's sweeps under way or
        failed."""
        asset_by_token = {asset.token_address: asset for asset in snapshot.chain.assets} if snapshot.chain else {}
        views = [
            InvoiceSweep(
                transaction_hash=event.transaction_hash,
                asset_symbol=asset.symbol,
                amount=self.decimal_amount_formatter.format_base_units(
                    event.amount_base_units, decimals=asset.decimals
                ),
                status=InvoiceSweepStatus.FINAL,
            )
            for event in snapshot.sweep_events
            if (asset := asset_by_token.get(event.token_address)) is not None
        ]
        views.extend(
            InvoiceSweep(
                transaction_hash=operation.transaction_hash,
                asset_symbol=None,
                amount=None,
                status=InvoiceSweepStatus(operation.status.value),
            )
            for operation in snapshot.operations
            if operation.kind == OperationKind.SWEEP and self.operation_facts_service.is_active(operation.status)
        )
        views.extend(
            InvoiceSweep(
                transaction_hash=operation.transaction_hash,
                asset_symbol=None,
                amount=None,
                status=InvoiceSweepStatus.FAILED,
            )
            for operation in snapshot.operations
            # A frozen key's sweep, ended so another key sweeps (2026-10-13), failed nothing the payer or account should
            # see.
            if operation.kind == OperationKind.SWEEP
            and operation.status == OperationStatus.FAILED
            and not self.operation_facts_service.is_sweep_for_another_key(operation)
        )
        return views

    def is_superseded_refund_failure(self, operation: OperationValue, *, later_refunds: list[OperationValue]) -> bool:
        """A failed refund followed by an attempt to the same sender in the same coin that was sent or is under way."""
        return operation.status == OperationStatus.FAILED and any(
            later_refund.status == OperationStatus.FINAL or self.operation_facts_service.is_active(later_refund.status)
            for later_refund in later_refunds
            if later_refund.recipient_address is not None
            and operation.recipient_address is not None
            and later_refund.recipient_address.casefold() == operation.recipient_address.casefold()
            and later_refund.asset_symbol == operation.asset_symbol
        )

    def present_refunds(self, snapshot: InvoiceSnapshot, *, hide_superseded_failures: bool) -> list[InvoiceRefund]:
        """Every refund attempt, oldest first; none on a chain that is switched off or in a coin no longer listed, whose
        decimals are unknown. With ``hide_superseded_failures`` (the payer's view) a failed attempt is left out once a
        later one to the same sender in the same coin replaced it."""
        if snapshot.chain is None:
            return []
        refund_operations = [operation for operation in snapshot.operations if operation.kind == OperationKind.REFUND]
        views: list[InvoiceRefund] = []
        for index, operation in enumerate(refund_operations):
            if hide_superseded_failures and self.is_superseded_refund_failure(
                operation, later_refunds=refund_operations[index + 1 :]
            ):
                continue
            if (
                operation.asset_symbol is None
                or operation.amount_base_units is None
                or (asset := self.chain_facts_service.find_asset(snapshot.chain, symbol=operation.asset_symbol)) is None
            ):
                # A coin no longer in chains.toml: without its decimals any amount shown would be wrong.
                continue
            views.append(
                InvoiceRefund(
                    transaction_hash=operation.transaction_hash,
                    to_address=operation.recipient_address,
                    asset_symbol=asset.symbol,
                    amount=self.decimal_amount_formatter.format_base_units(
                        operation.amount_base_units, decimals=asset.decimals
                    ),
                    status=operation.status,
                )
            )
        return views
