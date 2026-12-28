"""What the routes and the CLI do with invoices (PLAN.md sections 4, 6 and 7). Every write locks the invoice row, as the
watcher does, so the two never work on one invoice at once."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus
from io import BytesIO

from eth_utils import to_checksum_address
from fastapi import HTTPException
from redis.asyncio import Redis
import segno
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.account_events.service import AccountEventService
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import AssetConfiguration, ChainConfiguration, MoneroChainConfiguration
from app.payments.invoices.chain_prices_reader import ChainPricesReader
from app.payments.invoices.creation_limit_repository import InvoiceCreationLimitRepository
from app.payments.invoices.creation_limits import InvoiceCreationLimits
from app.payments.invoices.enums import InvoiceCreationChannel, InvoiceErrorCode, InvoiceEventType, InvoiceStatus
from app.payments.invoices.evm_deposit_targets import ZERO_ADDRESS, EVMDepositTargets
from app.payments.invoices.invoice_asset_choice import InvoiceAssetChoice
from app.payments.invoices.invoice_creation import InvoiceCreation
from app.payments.invoices.invoice_cursor_codec import InvoiceCursorCodec
from app.payments.invoices.invoice_facts_service import InvoiceFactsService
from app.payments.invoices.invoice_presenter import InvoicePresenter
from app.payments.invoices.invoice_price_presenter import InvoicePricePresenter
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import (
    EstimatedValue,
    InvoiceAccountResponse,
    InvoicePageResponse,
    InvoicePublicResponse,
    NewInvoice,
    PaymentLinkInvoiceCounts,
    PaymentOption,
    RefundOfferItemResponse,
    RefundOfferListResponse,
)
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIDsParser
from app.payments.invoices.payment_options import PaymentOptionPresenter
from app.payments.invoices.refund_eligibility_service import RefundEligibilityService
from app.payments.invoices.refundable_amounts_service import RefundableAmountsService
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import Invoice
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.monero_wallets.service import MoneroWalletService
from app.payments.price_quotes.models import ChainPrices
from app.payments.price_quotes.quote_facts_service import QuoteFactsService
from app.payments.price_quotes.service import PriceQuoteService
from app.payments.settlements.enums import OperationStatus
from app.payments.settlements.models import RefundOfferDraft
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.service import SettlementService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)


class InvoiceService:
    def __init__(self, session: AsyncSession, *, redis: Redis, wiring: InvoiceWiring) -> None:
        self.repository = InvoiceRepository(session=session)
        self.wiring = wiring
        self.chains_service = wiring.chains_service
        self.invoice_facts_service = InvoiceFactsService()
        self.invoice_cursor_codec = InvoiceCursorCodec()
        self.monero_payment_rules = MoneroPaymentRules()
        self.price_quote_service = PriceQuoteService(
            session, redis=redis, chains_service=wiring.chains_service, chainlink_clients=wiring.chainlink_clients
        )
        self.settlement_service = SettlementService(session, operator_key_addresses=wiring.operator_key_addresses)
        self.account_event_service = AccountEventService(
            session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
        )
        self.account_preferences_service = AccountPreferencesService(session, chains_service=wiring.chains_service)
        self.monero_wallet_service = MoneroWalletService(
            session,
            chains_service=wiring.chains_service,
            monero_sidecar=wiring.monero_sidecar,
            private_view_key_encryption_key=wiring.monero_private_view_key_encryption_key,
        )
        self.evm_deposit_targets = EVMDepositTargets(repository=self.repository, wiring=wiring)
        self.invoice_creation = InvoiceCreation(
            repository=self.repository,
            wiring=wiring,
            price_quote_service=self.price_quote_service,
            monero_wallet_service=self.monero_wallet_service,
            creation_limits=InvoiceCreationLimits(
                repository=InvoiceCreationLimitRepository(session=session),
                invoice_settings=wiring.invoice_settings,
                ip_hash_salt=wiring.screening_settings.ip_hash_salt,
            ),
            evm_deposit_targets=self.evm_deposit_targets,
            account_preferences_service=self.account_preferences_service,
        )
        self.invoice_asset_choice = InvoiceAssetChoice(
            wiring=wiring, invoice_creation=self.invoice_creation, evm_deposit_targets=self.evm_deposit_targets
        )

    # Reads

    def offered_assets_of_invoice(self, invoice: Invoice) -> dict[str, list[str]]:
        """The exact coins creation accepted per network, for the account's next invoice defaults."""
        return self.invoice_facts_service.get_offered_assets_by_chain(invoice)

    async def get_invoice(self, invoice_id: str, *, lock: bool = False) -> Invoice:
        invoice = await self.repository.find_invoice(invoice_id, lock=lock)
        if invoice is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=InvoiceErrorCode.INVOICE_NOT_FOUND)
        return invoice

    async def find_chain_prices(self, chain_key: str) -> ChainPrices | None:
        return await ChainPricesReader(self.price_quote_service).find_chain_prices(chain_key)

    async def load_snapshot(self, invoice: Invoice) -> InvoiceSnapshot:
        chain = self.chains_service.chains_by_key.get(invoice.chain_key)
        prices = await self.find_chain_prices(invoice.chain_key) if chain is not None else None
        offered_chains: dict[str, ChainConfiguration] = {}
        option_prices_by_chain: dict[str, ChainPrices] = {}
        if invoice.status == InvoiceStatus.AWAITING_ASSET:
            # Each offered chain priced on its own: one chain's feeds failing leaves the others' options intact.
            offered_chains = {
                key: self.chains_service.chains_by_key[key]
                for key in self.invoice_facts_service.get_offered_assets_by_chain(invoice)
                if key in self.chains_service.chains_by_key
            }
            option_prices_by_chain = await ChainPricesReader(self.price_quote_service).find_prices_by_chain(
                [key for key in offered_chains if key != invoice.chain_key]
            )
            if prices is not None:
                option_prices_by_chain[invoice.chain_key] = prices
        return InvoiceSnapshot(
            invoice=invoice,
            chain=chain,
            asset=ChainFactsService().find_asset(chain, symbol=invoice.asset_symbol)
            if chain is not None and invoice.asset_symbol is not None
            else None,
            monero_payments=await self.repository.list_monero_payments([invoice.id])
            if self.is_monero_chain(chain)
            else [],
            payments=await self.repository.list_payments([invoice.id]),
            stray_payments=await self.repository.list_stray_payments([invoice.id]),
            sweep_events=await self.repository.list_sweep_events(
                invoice.chain_key,
                deposit_addresses=[invoice.deposit_address] if invoice.deposit_address is not None else [],
            ),
            operations=await self.settlement_service.list_operations_for_invoices([invoice.id]),
            latest_quote=await self.price_quote_service.find_latest_quote(invoice.id),
            prices=prices,
            offered_chains=offered_chains,
            option_prices_by_chain=option_prices_by_chain,
            minimum_refund_usd=self.wiring.invoice_settings.minimum_refund_usd,
            public_base_url=self.wiring.public_base_url,
            float_refunds_allowed=self.allows_float_refunds(invoice),
            seller_support_contact=await self.account_preferences_service.find_seller_support_contact(
                invoice.account_id
            ),
        )

    def is_monero_invoice(self, invoice: Invoice) -> bool:
        return self.is_monero_chain(self.chains_service.get_chain(invoice.chain_key))

    def is_monero_chain(self, chain: ChainConfiguration | None) -> bool:
        match chain:
            case MoneroChainConfiguration():
                return True
            case _:
                return False

    def allows_float_refunds(self, invoice: Invoice) -> bool:
        """Never on Monero: nothing can go back there (ring signatures hide the sender; PLAN.md section 14). Nor on a
        chain that is switched off, where nothing is sent."""
        invoice_settings = self.wiring.invoice_settings
        return (
            invoice.chain_key in self.chains_service.chains_by_key
            and not self.is_monero_invoice(invoice)
            and RefundEligibilityService().pays_the_operator(
                invoice,
                operator_account_ids=OperatorAccountIDsParser().parse_operator_account_ids(
                    invoice_settings.operator_account_ids_text
                ),
                operator_destination_address=invoice_settings.default_destination_address,
            )
        )

    async def get_account_invoice(self, invoice_id: str, *, account_id: int, lock: bool = False) -> Invoice:
        """The account's own invoice; another's (or one made signed out) is not found, as if it did not exist."""
        invoice = await self.get_invoice(invoice_id, lock=lock)
        if invoice.account_id != account_id:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=InvoiceErrorCode.INVOICE_NOT_FOUND)
        return invoice

    async def read_account_invoice(self, invoice_id: str, *, account_id: int) -> InvoiceAccountResponse:
        invoice = await self.get_account_invoice(invoice_id, account_id=account_id)
        return InvoicePresenter().present_account_invoice(await self.load_snapshot(invoice))

    async def read_public_invoice(self, invoice_id: str) -> InvoicePublicResponse:
        return InvoicePresenter().present_public_invoice(await self.load_snapshot(await self.get_invoice(invoice_id)))

    async def list_account_invoices(
        self,
        account_id: int,
        *,
        status: InvoiceStatus | None,
        page_limit: int,
        cursor: str | None,
        order_id: str | None = None,
        order_id_prefix: str | None = None,
        paid_from: datetime | None = None,
    ) -> InvoicePageResponse:
        """The account's invoices, newest first; with ``order_id`` only the one invoice it names (0 or 1
        items: ``order_id`` is unique per account), so a server can find what it made (2026-10-12); with
        ``order_id_prefix`` those whose ``order_id`` starts with it, so a server lists one customer's (2026-10-15)."""
        if order_id is not None and order_id_prefix is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CONFLICTING_FIELDS)
        if order_id is not None:
            found = await self.repository.find_account_invoice_by_order_id(order_id, account_id=account_id)
            found_invoices = (
                [found]
                if found is not None
                and (status is None or found.status == status)
                and (paid_from is None or (found.paid_at is not None and found.paid_at >= paid_from))
                else []
            )
            return await self.present_account_invoice_page(
                [(invoice.created_at, invoice) for invoice in found_invoices], page_limit=page_limit
            )
        invoices = await self.repository.list_account_invoices_page(
            account_id,
            status=status,
            order_id_prefix=order_id_prefix,
            paid_from=paid_from,
            after=self.invoice_cursor_codec.decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        return await self.present_account_invoice_page(
            [(invoice.created_at, invoice) for invoice in invoices], page_limit=page_limit
        )

    async def present_account_invoice_page(
        self, invoices_by_moment: list[tuple[datetime, Invoice]], *, page_limit: int
    ) -> InvoicePageResponse:
        """A page of invoices read with one past it, each with the time its list orders by."""
        return InvoicePageResponse(
            items=[
                InvoicePresenter().present_account_invoice(await self.load_snapshot(invoice))
                for _, invoice in invoices_by_moment[:page_limit]
            ],
            next_cursor=self.invoice_cursor_codec.encode_next_cursor(
                [(moment, invoice.id) for moment, invoice in invoices_by_moment], page_limit=page_limit
            ),
        )

    # Quantity links (payments/payment_links reads its invoices only through these)

    async def count_payment_link_invoices(self, payment_link_ids: list[str]) -> dict[str, PaymentLinkInvoiceCounts]:
        """Every listed link's counts, zero for a link with no invoice yet."""
        counts = await self.repository.count_payment_link_invoices(payment_link_ids)
        counts_by_link: dict[str, PaymentLinkInvoiceCounts] = {}
        for payment_link_id in payment_link_ids:
            slots_held, slots_held_for_good, paid = counts.get(payment_link_id, (0, 0, 0))
            counts_by_link[payment_link_id] = PaymentLinkInvoiceCounts(
                slots_held=slots_held, slots_held_for_good=slots_held_for_good, paid=paid
            )
        return counts_by_link

    async def list_payment_link_invoices(
        self, payment_link_id: str, *, account_id: int, page_limit: int, cursor: str | None
    ) -> InvoicePageResponse:
        """The link's invoices, newest first, as the account sees them; only the account's own."""
        invoices = await self.repository.list_payment_link_invoices_page(
            payment_link_id,
            account_id=account_id,
            after=self.invoice_cursor_codec.decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        return await self.present_account_invoice_page(
            [(invoice.created_at, invoice) for invoice in invoices], page_limit=page_limit
        )

    # Invoice schedules (payments/invoice_schedules reads its invoices only through this)

    async def list_invoice_schedule_invoices(
        self, invoice_schedule_id: str, *, account_id: int, page_limit: int, cursor: str | None
    ) -> InvoicePageResponse:
        """The schedule's invoices, newest period first, as the account sees them; only the account's own."""
        invoices = await self.repository.list_invoice_schedule_invoices_page(
            invoice_schedule_id,
            account_id=account_id,
            after=self.invoice_cursor_codec.decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        return await self.present_account_invoice_page(
            [
                (invoice.invoice_schedule_period_start, invoice)
                for invoice in invoices
                # Set on every invoice a schedule made.
                if invoice.invoice_schedule_period_start is not None
            ],
            page_limit=page_limit,
        )

    async def invoice_schedule_period_is_billed(self, invoice_schedule_id: str, *, period_start: datetime) -> bool:
        return await self.repository.invoice_schedule_period_is_billed(invoice_schedule_id, period_start=period_start)

    async def account_order_id_is_used(self, order_id: str, *, account_id: int) -> bool:
        """An invoice of the account (its current one, after refreshes) already has this order id."""
        return await self.repository.find_account_invoice_by_order_id(order_id, account_id=account_id) is not None

    async def read_fiat_payment_options(
        self,
        fiat_amount: Decimal,
        *,
        fiat_currency: str,
        first_chain_key: str,
        offered_assets_by_chain: dict[str, list[str]],
    ) -> tuple[EstimatedValue, list[PaymentOption]]:
        """A fiat amount's USD and EUR worth (by the first offered chain's feeds) and every offered chain's options (not
        quotes); a chain without a feed has options with no amount and leaves the rest alone."""
        prices_by_chain = await ChainPricesReader(self.price_quote_service).find_prices_by_chain(
            list(offered_assets_by_chain)
        )
        first_prices = prices_by_chain.get(first_chain_key)
        estimated_value = InvoicePricePresenter().present_fiat_value(
            fiat_amount,
            fiat_currency=fiat_currency,
            eur_price_usd=first_prices.eur_price_usd if first_prices else None,
        )
        chains_by_key = {key: self.chains_service.get_chain(key) for key in offered_assets_by_chain}
        return (
            estimated_value,
            PaymentOptionPresenter().present_payment_options(
                chains_by_key,
                offered_assets_by_chain=offered_assets_by_chain,
                prices_by_chain=prices_by_chain,
                fiat_amount=fiat_amount,
                fiat_currency=fiat_currency,
            ),
        )

    async def render_invoice_qr_svg(self, invoice_id: str, *, address_only: bool) -> str:
        view = await self.read_public_invoice(invoice_id)
        text = view.deposit_address if address_only else view.payment_uri
        if text is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.ASSET_NOT_PICKED)
        buffer = BytesIO()
        segno.make(text, error="m").save(buffer, kind="svg", scale=8, border=2, xmldecl=False, svgns=True)
        return buffer.getvalue().decode()

    # Making invoices

    async def sum_finalized_deposit_sweeps(
        self, chain_key: str, *, deposit_addresses: list[str], up_to_block_number: int
    ) -> dict[tuple[str, str | None], int]:
        """What the factory's stored ``DepositSwept`` events moved out of each deposit per token (None for the native
        coin) at or before the block, whoever swept: the swept part of a deposit's gross (PLAN.md section 4). Static
        deposit addresses read theirs here (PLAN.md section 17); the keys are lowercased addresses."""
        swept_by_deposit_and_token: dict[tuple[str, str | None], int] = {}
        for deposit_address, token_address, total in await self.repository.sum_sweep_events_up_to_block(
            chain_key, deposit_addresses=deposit_addresses, up_to_block_number=up_to_block_number
        ):
            key = (deposit_address.lower(), token_address.lower() if token_address else None)
            swept_by_deposit_and_token[key] = swept_by_deposit_and_token.get(key, 0) + total
        return swept_by_deposit_and_token

    def list_invoiceable_evm_chain_keys(self) -> list[str]:
        """The enabled EVM chains with a deployed factory, in ``PAY_ENABLED_CHAINS`` order (signed-out invoices stay EVM,
        PLAN.md section 14): the chains `/`'s one-tap invoices offer (PLAN.md section 15)."""
        chain_keys = [chain.key for chain in self.chains_service.evm_chains if chain.key in self.wiring.factory_clients]
        if not chain_keys:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        return chain_keys

    async def create_invoice(
        self,
        new_invoice: NewInvoice,
        *,
        client_ip_address: str | None,
        creation_channel: InvoiceCreationChannel = InvoiceCreationChannel.WEB,
    ) -> Invoice:
        return await self.invoice_creation.create_invoice(
            new_invoice, client_ip_address=client_ip_address, creation_channel=creation_channel
        )

    # Account actions

    async def change_status(self, invoice: Invoice, *, status: InvoiceStatus, event_type: InvoiceEventType) -> None:
        logger.info(
            "Invoice status changed", invoice_id=invoice.id, previous_status=invoice.status.value, status=status.value
        )
        invoice.status = status
        await self.record_invoice_event(invoice, event_type=event_type)

    async def record_invoice_event(self, invoice: Invoice, *, event_type: InvoiceEventType) -> None:
        """An account event on this session, so it commits with the change it describes; an invoice made signed out
        has no account, and its event is kept but streamed to nobody."""
        await self.repository.session.flush()
        await self.repository.session.refresh(invoice)
        invoice_json = (
            InvoicePresenter().present_account_invoice(await self.load_snapshot(invoice)).model_dump(mode="json")
        )
        await self.account_event_service.record_account_event(
            invoice.id, account_id=invoice.account_id, event_type=event_type.value, data={"invoice": invoice_json}
        )

    async def cancel_invoice(self, invoice_id: str, *, account_id: int) -> InvoiceAccountResponse:
        invoice = await self.get_account_invoice(invoice_id, account_id=account_id, lock=True)
        if invoice.status == InvoiceStatus.CANCELLED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_CANCELLED)
        if invoice.status == InvoiceStatus.EXPIRED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_EXPIRED)
        cancellable = {InvoiceStatus.AWAITING_ASSET, InvoiceStatus.AWAITING_PAYMENT}
        if invoice.status not in cancellable or invoice.received_base_units or invoice.latest_gross_base_units:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_HAS_PAYMENT)
        # No coin picked yet: no address was shown, so no money can be on its way.
        if invoice.status != InvoiceStatus.AWAITING_ASSET and self.is_monero_invoice(invoice):
            now = datetime.now(UTC)
            payment_rows = await self.repository.list_monero_payments([invoice.id], lock=True)
            if any(
                self.monero_payment_rules.is_in_block(row) or self.monero_payment_rules.is_on_its_way(row, now=now)
                for row in payment_rows
            ):
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY
                )
        invoice.closed_at = datetime.now(UTC)
        await self.change_status(invoice, status=InvoiceStatus.CANCELLED, event_type=InvoiceEventType.CANCELLED)
        return await self.read_account_invoice(invoice_id, account_id=account_id)

    async def accept_partial(self, invoice_id: str, *, account_id: int) -> InvoiceAccountResponse:
        """The account takes an underpaid amount as paid; the watcher then sweeps what the deposit holds at finality
        (or closes it when empty: a third party may have swept it already, 2026-10-09)."""
        invoice = await self.get_account_invoice(invoice_id, account_id=account_id, lock=True)
        if invoice.status != InvoiceStatus.UNDERPAID:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_NOT_UNDERPAID)
        snapshot = await self.load_snapshot(invoice)
        # A stray coin sent back is not this invoice's money going back (INC-001).
        if any(
            operation.status != OperationStatus.FAILED
            for operation in RefundableAmountsService().list_refunds_in_asset(
                snapshot.operations, asset_symbol=invoice.asset_symbol
            )
        ):
            # Its money is being or was given back: paid it is not (2026-10-09).
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_ALREADY_REFUNDED)
        invoice.partial = True
        invoice.paid_at = datetime.now(UTC)
        invoice.amount_due_base_units = invoice.received_base_units
        if self.is_monero_invoice(invoice):
            # The money is in the receiver's wallet already: nothing is swept, so it closes now.
            invoice.closed_at = invoice.paid_at
        await self.change_status(invoice, status=InvoiceStatus.PAID, event_type=InvoiceEventType.PAID)
        return await self.read_account_invoice(invoice_id, account_id=account_id)

    async def request_sweep(self, invoice: Invoice, *, skipped_token_addresses: Sequence[str] = ()) -> bool:
        """False on Monero, where the payer pays the receiver's own wallet and there is nothing to sweep."""
        if self.is_monero_invoice(invoice):
            return False
        return await self.settlement_service.request_sweep(
            invoice.id,
            chain_key=invoice.chain_key,
            deposit_address=self.invoice_facts_service.require_deposit_address(invoice),
            invoice_salt=invoice.invoice_salt,
            destination_address=invoice.destination_address,
            skipped_token_addresses=skipped_token_addresses,
        )

    async def request_sweep_of_a_closing_deposit(self, invoice: Invoice, *, asset: AssetConfiguration) -> None:
        """Sweep a deposit being closed only when its last reading holds at least the minimum sweep: a third party may
        have swept it already (2026-10-09, live: a sweep of an empty deposit paid gas for nothing). Money that comes
        later is the rescan's."""
        if invoice.latest_balance_base_units >= AssetFactsService().get_minimum_sweep_base_units(asset):
            await self.request_sweep(invoice)

    async def sweep_invoice_by_hand(self, invoice_id: str, *, skipped_asset_symbols: Sequence[str] = ()) -> bool:
        """The CLI's ``sweep-invoice``: clear ``sweep_blocked`` and record a sweep, leaving out the configured tokens
        ``skipped_asset_symbols`` names (the contract always forwards the native coin); False when one is active."""
        invoice = await self.get_invoice(invoice_id, lock=True)
        self.chains_service.get_evm_chain(invoice.chain_key)
        skipped_assets = [
            self.chains_service.get_asset(invoice.chain_key, symbol=symbol) for symbol in skipped_asset_symbols
        ]
        if any(asset.token_address is None for asset in skipped_assets):
            raise ValueError("skip-token: the contract always forwards the native coin; it cannot be skipped")
        invoice.sweep_blocked = False
        return await self.request_sweep(
            invoice, skipped_token_addresses=[asset.token_address for asset in skipped_assets if asset.token_address]
        )

    # Payer actions

    async def choose_asset(self, invoice_id: str, *, chain_key: str | None, asset_symbol: str) -> InvoicePublicResponse:
        """Pick the (chain, asset) of an ``awaiting_asset`` invoice: starts its quote and its lifetime. ``chain_key`` may
        be left out only when the coin is offered on one chain."""
        invoice = await self.get_invoice(invoice_id, lock=True)
        await self.invoice_asset_choice.choose_asset(invoice, chain_key=chain_key, asset_symbol=asset_symbol)
        await self.repository.session.flush()
        return await self.read_public_invoice(invoice_id)

    async def refresh_quote(self, invoice_id: str) -> InvoicePublicResponse:
        """A fresh quote for the remainder of an underpaid fiat invoice whose quote lapsed (PLAN.md section 4)."""
        invoice = await self.get_invoice(invoice_id, lock=True)
        now = datetime.now(UTC)
        if (
            invoice.status != InvoiceStatus.UNDERPAID
            or invoice.closed_at is not None
            # It may stay open a while longer, only for top-ups already mined.
            or self.invoice_facts_service.is_underpaid_past_top_up_deadline(invoice, moment=now)
            or invoice.fiat_amount is None
            or invoice.fiat_currency is None
            or invoice.asset_symbol is None
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.QUOTE_NOT_REFRESHABLE)
        # A refund under way sends the money back; a fresh quote would ask the payer to top up what is leaving (the
        # page hides "Refresh price" then, UX-019; this holds for any caller, 2026-10-12).
        snapshot = await self.load_snapshot(invoice)
        if any(
            OperationFactsService().is_active(operation.status)
            for operation in RefundableAmountsService().list_refunds_in_asset(
                snapshot.operations, asset_symbol=invoice.asset_symbol
            )
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.QUOTE_BLOCKED_BY_REFUND)
        latest_quote = await self.price_quote_service.find_latest_quote(invoice.id)
        if latest_quote is not None and QuoteFactsService().is_live_at(latest_quote, moment=now):
            return await self.read_public_invoice(invoice_id)
        asset = self.chains_service.get_asset(invoice.chain_key, symbol=invoice.asset_symbol)
        quote = await self.price_quote_service.create_quote(
            invoice.id,
            chain_key=invoice.chain_key,
            asset=asset,
            fiat_currency=invoice.fiat_currency,
            fiat_amount=invoice.fiat_amount - invoice.credited_fiat_amount,
            lifetime_seconds=invoice.lifetime_seconds,
        )
        invoice.amount_due_base_units = invoice.received_base_units + quote.amount_base_units
        await self.repository.session.flush()
        return await self.read_public_invoice(invoice_id)

    # Refunds (PLAN.md section 6)

    async def create_refund_offers(self, invoice_id: str) -> RefundOfferListResponse:
        """Not screened: only the address that paid can sign for the money, and screening a payer at refund time
        could refuse the payer who paid (2026-10-09)."""
        invoice = await self.get_invoice(invoice_id, lock=True)
        chain = self.chains_service.get_chain(invoice.chain_key)
        snapshot = await self.load_snapshot(invoice)
        asset = snapshot.asset
        if asset is None or invoice.status not in {InvoiceStatus.OVERPAID, InvoiceStatus.UNDERPAID}:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.NOTHING_TO_REFUND)
        if not snapshot.float_refunds_allowed:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.REFUND_RECEIVER_PAID_DIRECTLY
            )
        if RefundEligibilityService().is_underpaid_within_payment_window(invoice, now=datetime.now(UTC)):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.REFUND_TOO_EARLY)
        self.raise_if_top_up_is_underway(snapshot)
        if any(
            OperationFactsService().is_active(operation.status)
            for operation in RefundableAmountsService().list_refunds_in_asset(
                snapshot.operations, asset_symbol=invoice.asset_symbol
            )
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.REFUND_UNDERWAY)
        offerable_senders = [
            sender
            for sender in RefundableAmountsService().compute_refundable_split(snapshot).senders
            if sender.refundable_base_units > 0 and not sender.sender_has_code
        ]
        if offerable_senders and not RefundEligibilityService().has_usd_price(asset, snapshot=snapshot):
            # Without a price the minimum is unknown, not missed (``RefundOfferPresenter``, 2026-10-13).
            raise HTTPException(status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.PRICE_UNAVAILABLE)
        drafts = [
            RefundOfferDraft(sender_address=sender.sender, amount_base_units=sender.refundable_base_units)
            for sender in offerable_senders
            if RefundEligibilityService().is_at_least_minimum(sender.refundable_base_units, snapshot=snapshot)
        ]
        if not drafts:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.NOTHING_TO_REFUND)
        offers = await self.settlement_service.create_refund_offers(
            invoice.id,
            public_base_url=self.wiring.public_base_url,
            chain=self.chains_service.get_evm_chain(chain.key),
            deposit_address=self.invoice_facts_service.require_deposit_address(invoice),
            asset=asset,
            drafts=drafts,
        )
        return RefundOfferListResponse(
            items=[
                RefundOfferItemResponse(
                    to_address=offer.sender_address,
                    amount=DecimalAmountFormatter().format_base_units(offer.amount_base_units, decimals=asset.decimals),
                    asset_symbol=offer.asset_symbol,
                    nonce=offer.nonce,
                    message=offer.message,
                    expires_at=offer.expires_at,
                )
                for offer in offers
            ],
            next_cursor=None,
        )

    async def refund_overpaid_excess_automatically(self, invoice: Invoice) -> set[str]:
        """Sends each sender's overpaid excess back from the float once it is final, only on invoices that pay the
        operator. A sender who already had a refund gets no second automatic one, so a refund that keeps failing cannot
        burn gas in a loop. Returns the coins whose decision waits for a price."""
        if (
            invoice.status != InvoiceStatus.OVERPAID
            or invoice.asset_symbol is None
            or not self.allows_float_refunds(invoice)
        ):
            return set()
        snapshot = await self.load_snapshot(invoice)
        asset = snapshot.asset
        if asset is None:
            return set()
        senders_refunded_before = {
            operation.recipient_address
            for operation in RefundableAmountsService().list_refunds_in_asset(
                snapshot.operations, asset_symbol=invoice.asset_symbol
            )
        }
        for sender in RefundableAmountsService().compute_refundable_split(snapshot).senders:
            # A mint's 0x0 sender is the owner's to settle; rows stored before 2026-10-13 say it has no code.
            if (
                sender.refundable_base_units <= 0
                or sender.sender_has_code
                or sender.sender == ZERO_ADDRESS
                or sender.sender in senders_refunded_before
            ):
                continue
            if not RefundEligibilityService().has_usd_price(asset, snapshot=snapshot):
                return {asset.symbol}
            if not RefundEligibilityService().is_at_least_minimum(sender.refundable_base_units, snapshot=snapshot):
                continue
            operation = await self.settlement_service.record_refund(
                invoice.id,
                chain_key=invoice.chain_key,
                asset=asset,
                recipient_address=sender.sender,
                amount_base_units=sender.refundable_base_units,
            )
            logger.info(
                "Overpay excess sent back to its sender automatically once final",
                invoice_id=invoice.id,
                operation_id=operation.operation_id,
            )
        return set()

    async def refund_stray_payments_automatically(self, invoice: Invoice) -> set[str]:
        """Sends money in a coin the invoice did not ask for back to its sender once final, only on invoices that pay
        the operator. A sender with a refund in that coin that is not final gets no new one, so a refund that keeps
        failing cannot burn gas in a loop. Returns the coins whose decision waits for a price."""
        if not self.allows_float_refunds(invoice):
            return set()
        snapshot = await self.load_snapshot(invoice)
        deferred_asset_symbols: set[str] = set()
        for stray_refundable in RefundableAmountsService().compute_stray_refundables(snapshot):
            sender = stray_refundable.sender
            # A mint's 0x0 sender is the owner's to settle; rows stored before 2026-10-13 say it has no code.
            if (
                sender is None
                or sender == ZERO_ADDRESS
                or stray_refundable.sender_has_code
                or stray_refundable.refundable_base_units <= 0
            ):
                continue
            refunds_not_final = [
                operation
                for operation in RefundableAmountsService().list_refunds_in_asset(
                    snapshot.operations, asset_symbol=stray_refundable.asset.symbol
                )
                if operation.recipient_address == sender and operation.status != OperationStatus.FINAL
            ]
            if refunds_not_final:
                continue
            if not RefundEligibilityService().has_usd_price(stray_refundable.asset, snapshot=snapshot):
                deferred_asset_symbols.add(stray_refundable.asset.symbol)
                continue
            if not RefundEligibilityService().is_asset_amount_at_least_minimum(
                stray_refundable.refundable_base_units, asset=stray_refundable.asset, snapshot=snapshot
            ):
                continue
            operation = await self.settlement_service.record_refund(
                invoice.id,
                chain_key=invoice.chain_key,
                asset=stray_refundable.asset,
                recipient_address=sender,
                amount_base_units=stray_refundable.refundable_base_units,
            )
            logger.info(
                "Money in an asset the invoice did not ask for sent back to its sender automatically once final",
                invoice_id=invoice.id,
                operation_id=operation.operation_id,
                asset_symbol=stray_refundable.asset.symbol,
            )
        return deferred_asset_symbols

    async def request_signed_refund(self, invoice_id: str, *, nonce: str, signature: str) -> InvoicePublicResponse:
        """Recover the signer, consume the nonce, recheck the cap and record the refund, all in this transaction (not
        screened, as ``create_refund_offers``)."""
        invoice = await self.get_invoice(invoice_id, lock=True)
        offer = await self.settlement_service.consume_signed_refund_offer(invoice.id, nonce=nonce, signature=signature)
        await self.record_refund(invoice, sender=offer.sender_address, amount_base_units=offer.amount_base_units)
        return await self.read_public_invoice(invoice_id)

    async def create_account_refund(
        self, invoice_id: str, *, account_id: int, to_address: str, amount_text: str
    ) -> InvoiceAccountResponse:
        """The account's refund of its own invoice to a recorded sender (contract senders included), under the same
        caps and only on an invoice paying the operator (``record_refund``)."""
        invoice = await self.get_account_invoice(invoice_id, account_id=account_id, lock=True)
        if invoice.asset_symbol is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.NOTHING_TO_REFUND)
        asset = self.chains_service.get_asset(invoice.chain_key, symbol=invoice.asset_symbol)
        amount_base_units = BaseUnitConverter().to_base_units(
            BaseUnitConverter().parse_decimal_amount(amount_text),
            decimals=asset.decimals,
        )
        await self.record_refund(invoice, sender=to_checksum_address(to_address), amount_base_units=amount_base_units)
        return await self.read_account_invoice(invoice_id, account_id=account_id)

    def raise_if_top_up_is_underway(self, snapshot: InvoiceSnapshot) -> None:
        """A refund closes an open underpaid invoice, so it waits until money already seen for it is final and
        credited: that top-up may pay the invoice, and what may go back depends on it."""
        invoice = snapshot.invoice
        if (
            invoice.status == InvoiceStatus.UNDERPAID
            and invoice.closed_at is None
            and (
                invoice.latest_gross_base_units > invoice.received_base_units
                or any(not payment.final for payment in snapshot.payments)
            )
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY)

    async def record_refund(self, invoice: Invoice, *, sender: str, amount_base_units: int) -> None:
        """The one way a signed or account refund is recorded; refused unless the invoice pays the operator and its
        chain is switched on."""
        self.chains_service.get_chain(invoice.chain_key)
        snapshot = await self.load_snapshot(invoice)
        asset = snapshot.asset
        if asset is None or invoice.status not in {InvoiceStatus.OVERPAID, InvoiceStatus.UNDERPAID}:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.NOTHING_TO_REFUND)
        if not snapshot.float_refunds_allowed:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.REFUND_RECEIVER_PAID_DIRECTLY
            )
        if sender == ZERO_ADDRESS:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.NOTHING_TO_REFUND)
        self.raise_if_top_up_is_underway(snapshot)
        refundable = next(
            (
                share.refundable_base_units
                for share in RefundableAmountsService().compute_refundable_split(snapshot).senders
                if share.sender == sender
            ),
            0,
        )
        if amount_base_units <= 0 or amount_base_units > refundable:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.REFUND_AMOUNT_TOO_LARGE)
        await self.settlement_service.record_refund(
            invoice.id,
            chain_key=invoice.chain_key,
            asset=asset,
            recipient_address=sender,
            amount_base_units=amount_base_units,
        )
        if invoice.status == InvoiceStatus.UNDERPAID and invoice.closed_at is None:
            # A refunded underpaid invoice takes no more top-ups; what is in the deposit goes to the destination.
            invoice.closed_at = datetime.now(UTC)
            await self.request_sweep_of_a_closing_deposit(invoice, asset=asset)
