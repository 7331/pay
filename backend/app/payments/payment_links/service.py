"""PaymentLinkService: quantity links, on one session.

A payer's tap on a coin takes a slot: under a ``FOR UPDATE`` lock on the link row the slots held are counted and, while
one is free, a normal invoice is made through ``InvoiceService.create_invoice`` (the per-IP open-invoice cap and its
advisory lock included) in the same transaction. A second payer racing for the last slot waits on the row
lock and then counts the first one's committed invoice, so a link never hands out more slots than its quantity. Lock
order is link row, then the client network's advisory lock; nothing takes them the other way round.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.payments.accounts.models import AccountAccess, AccountApiTokenAccess
from app.payments.chains.accuracy_percent_formatter import AccuracyPercentFormatter
from app.payments.chains.models import EvmChainConfiguration, MoneroChainConfiguration
from app.payments.invoices.account_invoice_offer_resolver import AccountInvoiceOfferResolver
from app.payments.invoices.invoice_amount_rules import MINIMUM_FIAT_INVOICE_AMOUNT
from app.payments.invoices.invoice_cursor_codec import InvoiceCursorCodec
from app.payments.invoices.invoice_facts_service import InvoiceFactsService
from app.payments.invoices.invoice_price_presenter import InvoicePricePresenter
from app.payments.invoices.models import (
    InvoicePageResponse,
    InvoicePublicResponse,
    NewInvoice,
    PaymentLinkInvoiceCounts,
)
from app.payments.invoices.offered_chains import OfferedChainsResolver
from app.payments.invoices.offered_pair_finder import OfferedPairFinder
from app.payments.invoices.service import InvoiceService
from app.payments.payment_links.enums import PaymentLinkStatus
from app.payments.payment_links.models import (
    CreatePaymentLinkRequest,
    PaymentLinkAccountResponse,
    PaymentLinkClosed,
    PaymentLinkCreated,
    PaymentLinkInvoiceCreated,
    PaymentLinkPageResponse,
    PaymentLinkPublicResponse,
    PaymentLinkSoldOutRefused,
)
from app.payments.payment_links.repository import PaymentLinkRepository
from app.payments.payment_links.tables import PaymentLink
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.enums import ApiErrorCode
from app.shared.identifiers import PublicIdGenerator
from app.shared.logging import EventLogger

logger = EventLogger(__name__)


class PaymentLinkService:
    """An account's quantity links and the payer's tap that takes a slot of one, on one session."""

    def __init__(self, session: AsyncSession, *, invoice_service: InvoiceService) -> None:
        self.repository = PaymentLinkRepository(session=session)
        self.invoice_service = invoice_service
        self.chains_service = invoice_service.chains_service

    def get_offered_assets_by_chain(self, payment_link: PaymentLink) -> dict[str, list[str]]:
        """The link's offered chains and coins; a row from before migration 0027 offers its own chain and coins."""
        return InvoiceFactsService().put_first_chain_first(
            payment_link.offered_assets_by_chain or {payment_link.chain_key: list(payment_link.assets)},
            first_chain_key=payment_link.chain_key,
        )

    # Presenting

    def decide_status(self, payment_link: PaymentLink, *, counts: PaymentLinkInvoiceCounts) -> PaymentLinkStatus:
        if payment_link.closed_at is not None or payment_link.account_id is None:
            return PaymentLinkStatus.CLOSED
        if counts.paid >= payment_link.quantity:
            return PaymentLinkStatus.SOLD_OUT
        if counts.slots_held >= payment_link.quantity:
            return PaymentLinkStatus.ALL_TAKEN
        return PaymentLinkStatus.OPEN

    async def present_public(
        self, payment_link: PaymentLink, *, counts: PaymentLinkInvoiceCounts
    ) -> PaymentLinkPublicResponse:
        estimated_value, payment_options = await self.invoice_service.read_fiat_payment_options(
            payment_link.fiat_amount,
            fiat_currency=payment_link.fiat_currency,
            first_chain_key=payment_link.chain_key,
            offered_assets_by_chain=self.get_offered_assets_by_chain(payment_link),
        )
        status = self.decide_status(payment_link, counts=counts)
        return PaymentLinkPublicResponse(
            id=payment_link.id,
            url=f"{self.invoice_service.wiring.public_base_url}/l/{payment_link.id}",
            status=status,
            quantity=payment_link.quantity,
            slots_left=0 if status == PaymentLinkStatus.CLOSED else max(payment_link.quantity - counts.slots_held, 0),
            payment_options=payment_options,
            price=InvoicePricePresenter().present_fiat_price(
                payment_link.fiat_amount, fiat_currency=payment_link.fiat_currency
            ),
            estimated_value=estimated_value,
            note=payment_link.note,
            created_at=payment_link.created_at,
        )

    async def find_current_destination_address(self, payment_link: PaymentLink) -> str:
        """Where the link's next payer pays: on EVM the address it was made with; on Monero the account's active
        wallet, which each payer's invoice takes at the tap (a link is not an invoice: PLAN.md section 14). The
        address stored at creation stands only if the account has no active wallet there any more."""
        if payment_link.account_id is None:
            return payment_link.destination_address
        match self.chains_service.get_chain(payment_link.chain_key):
            case MoneroChainConfiguration():
                monero_wallet = await self.invoice_service.monero_wallet_service.find_active_wallet(
                    payment_link.account_id, chain_key=payment_link.chain_key
                )
                return monero_wallet.primary_address if monero_wallet is not None else payment_link.destination_address
            case _:
                return payment_link.destination_address

    async def present_account(
        self, payment_link: PaymentLink, *, counts: PaymentLinkInvoiceCounts
    ) -> PaymentLinkAccountResponse:
        public_payment_link_response = await self.present_public(payment_link, counts=counts)
        return PaymentLinkAccountResponse(
            id=public_payment_link_response.id,
            url=public_payment_link_response.url,
            status=public_payment_link_response.status,
            quantity=public_payment_link_response.quantity,
            slots_left=public_payment_link_response.slots_left,
            payment_options=public_payment_link_response.payment_options,
            price=public_payment_link_response.price,
            estimated_value=public_payment_link_response.estimated_value,
            note=public_payment_link_response.note,
            created_at=public_payment_link_response.created_at,
            destination_address=await self.find_current_destination_address(payment_link),
            lifetime_seconds=payment_link.lifetime_seconds,
            underpayment_tolerance_percent=(
                AccuracyPercentFormatter().format_percent(payment_link.accuracy_percent)
                if payment_link.accuracy_percent is not None
                else None
            ),
            return_url=payment_link.return_url,
            slots_held=counts.slots_held,
            paid_count=counts.paid,
            closed_at=payment_link.closed_at,
        )

    async def count_invoices(self, payment_link: PaymentLink) -> PaymentLinkInvoiceCounts:
        return (await self.invoice_service.count_payment_link_invoices([payment_link.id]))[payment_link.id]

    async def get_payment_link(self, payment_link_id: str, *, lock: bool = False) -> PaymentLink:
        payment_link = await self.repository.find_payment_link(payment_link_id, lock=lock)
        if payment_link is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.PAYMENT_LINK_NOT_FOUND, message="No payment link with that id."
            )
        return payment_link

    async def get_account_payment_link(
        self, payment_link_id: str, *, account_id: int, lock: bool = False
    ) -> PaymentLink:
        """The account's own link; another's is not found, as if it did not exist."""
        payment_link = await self.get_payment_link(payment_link_id, lock=lock)
        if payment_link.account_id != account_id:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.PAYMENT_LINK_NOT_FOUND, message="No payment link with that id."
            )
        return payment_link

    # The account

    async def create_payment_link(
        self, link_request: CreatePaymentLinkRequest, *, account_access: AccountAccess | AccountApiTokenAccess
    ) -> tuple[PaymentLinkAccountResponse, dict[str, list[str]]]:
        """The view and the coins each offered chain accepts (the account's new starting ticks there). Checked as an
        invoice would be (fiat amount, coins, destination on every offered chain) so every payer's invoice can be made;
        with no ``accepted_assets`` a chain that cannot be reached is left out, as on an invoice. On a Monero chain the account needs an active Monero wallet (``monero_wallet_missing`` without one) and the scanner
        sidecar must answer (503 ``monero_sidecar_unavailable`` otherwise, as an XMR invoice would be refused); each
        payer's tap takes the wallet active then, and the account view shows that one (PLAN.md section 14)."""
        account_id = account_access.account_id
        currency = link_request.price.currency.upper()
        offer = AccountInvoiceOfferResolver().resolve_account_invoice_offer(
            link_request.accepted_assets,
            invoiceable_evm_chain_keys=self.invoice_service.list_invoiceable_evm_chain_keys()
            if link_request.accepted_assets is None
            else [],
            currency=currency,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
        )
        offered = OfferedChainsResolver(self.chains_service).resolve_offered_assets(
            chain_keys=offer.chain_keys,
            asset_symbols=offer.assets,
            assets_by_chain=offer.assets_by_chain,
            defaulted_chains=offer.defaulted_chains,
        )
        chain = self.chains_service.get_chain(next(iter(offered)))
        for offered_chain_key in offered:
            match self.chains_service.get_chain(offered_chain_key):
                case EvmChainConfiguration() if offered_chain_key not in self.invoice_service.wiring.factory_clients:
                    raise ApiRefusalBuilder().build(
                        ApiErrorCode.FACTORY_NOT_DEPLOYED,
                        message=f"no deposit factory is configured on {offered_chain_key} yet",
                    )
                case _:
                    pass
        amount = BaseUnitConverter().parse_decimal_amount(link_request.price.amount, field_name="price.amount")
        if amount != amount.quantize(Decimal("0.01")):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="price.amount: at most 2 decimals for a fiat currency"
            )
        if amount < MINIMUM_FIAT_INVOICE_AMOUNT:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message=f"price.amount: the smallest invoice is {MINIMUM_FIAT_INVOICE_AMOUNT} {currency}",
            )
        offered_symbols = {
            chain_key: [asset.symbol for asset in chain_assets] for chain_key, chain_assets in offered.items()
        }
        match chain:
            case EvmChainConfiguration():
                evm_deposit_targets = self.invoice_service.evm_deposit_targets
                destination_address, passed_chains = await evm_deposit_targets.check_destination_on_offered_chains(
                    link_request.destination_address or account_access.payout_address,
                    chains=[self.chains_service.get_evm_chain(offered_chain_key) for offered_chain_key in offered],
                    allow_contract_destination=link_request.allow_contract_destination,
                    defaulted_chains=offer.defaulted_chains,
                )
                offered_symbols = {
                    passed_chain.key: offered_symbols[passed_chain.key] for passed_chain in passed_chains
                }
            case _:
                destination_address = await self.require_monero_destination_address(account_id, chain_key=chain.key)
        # A chain left out of the defaults above may have been the first one.
        first_chain_key = next(iter(offered_symbols))
        payment_link = await self.repository.insert_payment_link(
            PaymentLink(
                id=PublicIdGenerator().generate_public_id("lnk_"),
                account_id=account_id,
                chain_key=first_chain_key,
                assets=offered_symbols[first_chain_key],
                offered_assets_by_chain=offered_symbols,
                fiat_currency=currency,
                fiat_amount=amount,
                destination_address=destination_address,
                note=link_request.note,
                return_url=link_request.return_url,
                quantity=link_request.quantity,
                lifetime_seconds=link_request.lifetime_seconds,
                accuracy_percent=link_request.underpayment_tolerance_percent,
            )
        )
        logger.emit(
            PaymentLinkCreated(
                payment_link_id=payment_link.id, chain_key=first_chain_key, quantity=payment_link.quantity
            ),
        )
        return (
            await self.present_account(payment_link, counts=PaymentLinkInvoiceCounts(slots_held=0, paid=0)),
            offered_symbols,
        )

    async def require_monero_destination_address(self, account_id: int, *, chain_key: str) -> str:
        """The account's active wallet's address, refused without one or while the scanner sidecar does not answer."""
        monero_wallet = await self.invoice_service.monero_wallet_service.find_active_wallet(
            account_id, chain_key=chain_key
        )
        if monero_wallet is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.MONERO_WALLET_MISSING, message="monero_wallet: set a Monero wallet in settings first"
            )
        match await self.invoice_service.wiring.monero_sidecar.read_chain_health(chain_key):
            case MoneroSidecarFailureKind():
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.MONERO_SIDECAR_UNAVAILABLE,
                    message="the Monero scanner is not available right now; try again later",
                )
            case _:
                return monero_wallet.primary_address

    async def list_account_payment_links(
        self, account_id: int, *, page_limit: int, cursor: str | None
    ) -> PaymentLinkPageResponse:
        """The account's links, newest first."""
        payment_links = await self.repository.list_account_payment_links_page(
            account_id,
            after=InvoiceCursorCodec().decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        page_links = payment_links[:page_limit]
        counts_by_link = await self.invoice_service.count_payment_link_invoices([link.id for link in page_links])
        return PaymentLinkPageResponse(
            items=[
                await self.present_account(payment_link, counts=counts_by_link[payment_link.id])
                for payment_link in page_links
            ],
            next_cursor=InvoiceCursorCodec().encode_next_cursor(
                [(payment_link.created_at, payment_link.id) for payment_link in payment_links], page_limit=page_limit
            ),
        )

    async def read_account_payment_link(self, payment_link_id: str, *, account_id: int) -> PaymentLinkAccountResponse:
        payment_link = await self.get_account_payment_link(payment_link_id, account_id=account_id)
        return await self.present_account(payment_link, counts=await self.count_invoices(payment_link))

    async def list_payment_link_invoices(
        self, payment_link_id: str, *, account_id: int, page_limit: int, cursor: str | None
    ) -> InvoicePageResponse:
        payment_link = await self.get_account_payment_link(payment_link_id, account_id=account_id)
        return await self.invoice_service.list_payment_link_invoices(
            payment_link.id, account_id=account_id, page_limit=page_limit, cursor=cursor
        )

    async def close_payment_link(self, payment_link_id: str, *, account_id: int) -> PaymentLinkAccountResponse:
        """No new payer after this; invoices already made run their course."""
        payment_link = await self.get_account_payment_link(payment_link_id, account_id=account_id, lock=True)
        if payment_link.closed_at is None:
            payment_link.closed_at = datetime.now(UTC)
            await self.repository.session.flush()
            logger.emit(PaymentLinkClosed(payment_link_id=payment_link.id))
        return await self.present_account(payment_link, counts=await self.count_invoices(payment_link))

    # The payer

    async def read_public_payment_link(self, payment_link_id: str) -> PaymentLinkPublicResponse:
        payment_link = await self.get_payment_link(payment_link_id)
        return await self.present_public(payment_link, counts=await self.count_invoices(payment_link))

    async def create_payment_link_invoice(
        self, payment_link_id: str, *, chain_key: str | None, asset_symbol: str, client_ip_address: str
    ) -> InvoicePublicResponse:
        """Take a slot: the payer's own invoice in the picked coin on the picked chain, its quote live at once. 409 ``sold_out`` when every
        slot is paid or held by an open invoice, 409 ``payment_link_closed`` once closed."""
        payment_link = await self.get_payment_link(payment_link_id, lock=True)
        if payment_link.closed_at is not None or payment_link.account_id is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.PAYMENT_LINK_CLOSED, message="this link is closed; ask the seller for a new one"
            )
        # The pair is checked and the slot counted and taken under the link row lock, so a payer racing for the last
        # slot cannot oversell it whichever chain it picks.
        chosen_chain_key, chosen_symbol = OfferedPairFinder().find_offered_pair(
            self.get_offered_assets_by_chain(payment_link), chain_key=chain_key, asset_symbol=asset_symbol
        )
        # Counted under the row lock, after any earlier holder of it committed (READ COMMITTED reads afresh).
        counts = await self.count_invoices(payment_link)
        if counts.slots_held >= payment_link.quantity:
            logger.emit(
                PaymentLinkSoldOutRefused(payment_link_id=payment_link.id, quantity=payment_link.quantity),
            )
            raise ApiRefusalBuilder().build(
                ApiErrorCode.SOLD_OUT, message="sold out: every one of these is paid or being paid"
            )
        invoice = await self.invoice_service.create_invoice(
            NewInvoice(
                chain_keys=[chosen_chain_key],
                amount=payment_link.fiat_amount,
                currency=payment_link.fiat_currency,
                assets=[chosen_symbol],
                destination_address=payment_link.destination_address,
                account_id=payment_link.account_id,
                # Checked when the link was made; skipping the code read keeps the row lock short.
                allow_contract_destination=True,
                note=payment_link.note,
                lifetime_seconds=payment_link.lifetime_seconds,
                accuracy_percent=payment_link.accuracy_percent,
                return_url=payment_link.return_url,
                payment_link_id=payment_link.id,
            ),
            client_ip_address=client_ip_address,
        )
        logger.emit(
            PaymentLinkInvoiceCreated(
                payment_link_id=payment_link.id,
                invoice_id=invoice.id,
                slots_held=counts.slots_held + 1,
                quantity=payment_link.quantity,
            ),
        )
        return await self.invoice_service.read_public_invoice(invoice.id)
