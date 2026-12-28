"""Makes an invoice, and settles the payer's pick on one that offers several. With one chain it has its deposit address at
once, and with several it gets one when the payer picks, but the destination is already checked on every chain here."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http import HTTPStatus
import math

from fastapi import HTTPException
from sqlalchemy import ColumnElement
import structlog

from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import (
    AssetConfiguration,
    EVMChainConfiguration,
    MoneroChainConfiguration,
)
from app.payments.invoices.enums import (
    CHANNELS_CAPPED_PER_ACCOUNT,
    FiatCurrency,
    InvoiceCreationChannel,
    InvoiceErrorCode,
    InvoiceStatus,
)
from app.payments.invoices.evm_deposit_service import EVMDepositService
from app.payments.invoices.invoice_rules import InvoiceRules
from app.payments.invoices.models import InvoicePaymentTarget, InvoicePaymentTerms, NewInvoice
from app.payments.invoices.offered_chains import MINIMUM_FIAT_INVOICE_AMOUNT, InvoiceOffers
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import Invoice
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.payments.monero_wallets.service import MoneroWalletService
from app.payments.price_quotes.service import PriceQuoteService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.client_network import ClientNetworkHasher
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import PublicIDGenerator

logger = structlog.get_logger(__name__)

# The watcher closes a lapsed invoice on its next tick (chains.toml `poll_interval_seconds`, 1-2 s): a little room.
WATCHER_CLOSE_MARGIN_SECONDS = 5
# A full chain frees up as public invoices are paid or run out of time; no one invoice's clock says when.
PUBLIC_INVOICE_CAPACITY_RETRY_AFTER_SECONDS = 300


class InvoiceCreation:
    def __init__(
        self,
        *,
        repository: InvoiceRepository,
        wiring: InvoiceWiring,
        price_quote_service: PriceQuoteService,
        monero_wallet_service: MoneroWalletService,
        account_preferences_service: AccountPreferencesService,
        evm_deposit_service: EVMDepositService,
        invoice_offers: InvoiceOffers,
    ) -> None:
        self.repository = repository
        self.wiring = wiring
        self.chains_service = wiring.chains_service
        self.invoice_settings = wiring.invoice_settings
        self.price_quote_service = price_quote_service
        self.monero_wallet_service = monero_wallet_service
        self.account_preferences_service = account_preferences_service
        self.evm_deposit_service = evm_deposit_service
        self.invoice_offers = invoice_offers
        self.invoice_rules = InvoiceRules()

    async def create_invoice(
        self, new_invoice: NewInvoice, *, client_ip_address: str | None, creation_channel: InvoiceCreationChannel
    ) -> Invoice:
        """Makes an invoice, or returns the one its ``order_id`` already has, unless ``replace_expired`` asks for a new
        one after that one expired unpaid. An account's invoices with an ``order_id``, by session, API token or schedule,
        are made one at a time, so a repeated one in a burst finds the first."""
        chains = [self.chains_service.get_chain(chain_key) for chain_key in dict.fromkeys(new_invoice.offer.chain_keys)]
        offers_monero = any(chain in self.chains_service.monero_chains for chain in chains)
        if offers_monero and new_invoice.account_id is None:
            # An XMR invoice is paid to the account's Monero wallet, so a signed-out maker cannot offer it.
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)
        is_capped_per_account = creation_channel in CHANNELS_CAPPED_PER_ACCOUNT
        if is_capped_per_account and new_invoice.account_id is None:
            raise ValueError("an API token's or a schedule's invoice belongs to an account")
        if new_invoice.account_id is not None and (
            is_capped_per_account
            or new_invoice.order_id is not None
            # An XMR invoice takes this lock for its subaddress anyway. Here it always comes before the maker's
            # network's, so two requests never wait for each other.
            or offers_monero
        ):
            await self.repository.lock_account_invoice_creation(new_invoice.account_id)
        order_invoice, refreshed_invoice = await self.find_order_invoice_or_refreshable_invoice(new_invoice)
        if order_invoice is not None:
            return order_invoice
        offered = self.invoice_offers.resolve_offered_assets(new_invoice.offer)
        self.invoice_offers.raise_if_amount_is_invalid(
            new_invoice.amount, currency=new_invoice.currency, offered=offered
        )
        if new_invoice.callback_url is not None:
            await self.check_callback_url(new_invoice.callback_url, account_id=new_invoice.account_id)
        client_ip_hash, client_ipv6_48_hash = await self.admit_invoice_creation(
            new_invoice.account_id, client_ip_address=client_ip_address, creation_channel=creation_channel
        )
        await self.admit_public_invoice_on_chains(
            new_invoice, chain_keys=list(offered), creation_channel=creation_channel
        )
        invoice_id = PublicIDGenerator().generate_public_id("inv_")
        invoice_salt = self.evm_deposit_service.derive_invoice_salt(invoice_id)
        payment_target, offered = await self.find_payment_target(
            new_invoice, offered=offered, invoice_salt=invoice_salt
        )
        invoice = self.build_new_invoice_row(
            new_invoice,
            invoice_id=invoice_id,
            offered_assets=offered,
            invoice_salt=invoice_salt,
            payment_target=payment_target,
            client_ip_hash=client_ip_hash,
            client_ipv6_48_hash=client_ipv6_48_hash,
            payment_terms_by_chain=await self.find_payment_terms_by_chain(new_invoice, chain_keys=list(offered)),
        )
        if refreshed_invoice is not None:
            # The old row first: the order's one current invoice moves to the new row in this transaction.
            refreshed_invoice.refreshed_into_invoice_id = invoice.id
            await self.repository.session.flush()
            invoice.refreshed_from_invoice_id = refreshed_invoice.id
        await self.repository.insert_invoice(invoice)
        if (asset := self.invoice_offers.find_single_asset(offered)) is not None:
            await self.quote_whole_amount(invoice, asset=asset)
        self.log_invoice_created(invoice)
        if refreshed_invoice is not None:
            logger.info(
                "Expired invoice refreshed into a new one",
                invoice_id=invoice.id,
                refreshed_from_invoice_id=refreshed_invoice.id,
            )
        return invoice

    # A repeated order id

    async def find_order_invoice_or_refreshable_invoice(
        self, new_invoice: NewInvoice
    ) -> tuple[Invoice | None, Invoice | None]:
        """For an account's repeated ``order_id``: ``(the order's invoice to return, None)``, or ``(None, the order's
        expired invoice, locked)`` when ``replace_expired`` makes a new one in its place; ``(None, None)`` otherwise."""
        if new_invoice.order_id is None or new_invoice.account_id is None:
            return None, None
        if (
            existing := await self.repository.find_account_invoice_by_order_id(
                new_invoice.order_id, account_id=new_invoice.account_id
            )
        ) is None:
            return None, None
        if not new_invoice.replace_expired or existing.status is not InvoiceStatus.EXPIRED:
            return existing, None
        refreshed_invoice = await self.lock_refreshable_invoice(existing)
        if refreshed_invoice.refreshed_into_invoice_id is not None or (
            refreshed_invoice.status is not InvoiceStatus.EXPIRED
        ):
            # Another request refreshed it first: its new invoice is the order's now.
            current = await self.repository.find_account_invoice_by_order_id(
                new_invoice.order_id, account_id=new_invoice.account_id
            )
            return current or refreshed_invoice, None
        return None, refreshed_invoice

    async def lock_refreshable_invoice(self, expired_invoice: Invoice) -> Invoice:
        """Locks the order's expired invoice until its replacement is saved, so two requests make one new invoice. It
        raises ``invoice_not_replaceable`` once any money reached the old one, because the payer could then pay twice. A
        payment that is not mined yet cannot be seen, so that one still lands on the old invoice as late money."""
        if (locked := await self.repository.find_invoice(expired_invoice.id, lock=True)) is None:
            raise RuntimeError("an invoice found by its order id is gone")
        if locked.refreshed_into_invoice_id is not None or locked.status is not InvoiceStatus.EXPIRED:
            return locked
        if (
            locked.late_payment
            or locked.received_base_units
            or locked.latest_gross_base_units
            or await self.repository.invoice_has_money_rows(locked.id)
            or await self.deposit_holds_sweepable_balance(locked)
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_NOT_REPLACEABLE)
        return locked

    async def deposit_holds_sweepable_balance(self, invoice: Invoice) -> bool:
        """False for a Monero invoice, or an EVM one whose payer never picked a coin: they have no deposit to read
        here."""
        chain = self.chains_service.get_chain(invoice.chain_key)
        if invoice.deposit_address is None:
            return False
        match chain:
            case EVMChainConfiguration():
                return await self.evm_deposit_service.holds_sweepable_balance(invoice.deposit_address, chain=chain)
            case _:
                return False

    async def check_callback_url(self, callback_url: str, *, account_id: int | None) -> None:
        """An account invoice's ``callback_url`` passes the account webhook's URL rules and needs the account's webhook
        secret to sign with (``InvoiceCallbackURLCheck``)."""
        if account_id is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CALLBACK_URL_NEEDS_ACCOUNT)
        await self.wiring.invoice_callback_url_check(self.repository.session).check_invoice_callback_url(
            account_id, callback_url=callback_url
        )

    # Who may make one more invoice

    async def admit_invoice_creation(
        self, account_id: int | None, *, client_ip_address: str | None, creation_channel: InvoiceCreationChannel
    ) -> tuple[str | None, str | None]:
        """Raises past the cap that applies; answers the client network hashes a web invoice keeps, its /64 (or IPv4
        address) and, from IPv6, its /48 (none for an API token's or a schedule's: no payer's network made it).
        Counted under a lock, so a burst cannot pass the cap; the /64's lock always comes before its /48's."""
        if creation_channel in CHANNELS_CAPPED_PER_ACCOUNT and account_id is not None:
            if (
                await self.repository.count_open_invoices(Invoice.account_id == account_id)
                >= self.invoice_settings.maximum_open_invoices_per_account
            ):
                raise HTTPException(
                    status_code=HTTPStatus.TOO_MANY_REQUESTS, detail=RequestErrorCode.TOO_MANY_OPEN_INVOICES
                )
            return None, None
        if client_ip_address is None:
            raise ValueError("a web invoice is counted against the network that made it")
        ip_hash_salt = self.wiring.screening_settings.ip_hash_salt.get_secret_value()
        client_ip_hash = ClientNetworkHasher().hash_client_network(client_ip_address, salt=ip_hash_salt)
        await self.repository.lock_client_ip_hash(client_ip_hash)
        await self.raise_if_too_many_open_invoices(
            Invoice.client_ip_hash == client_ip_hash,
            maximum_open_invoices=self.invoice_settings.maximum_open_invoices_per_ip,
        )
        if (
            client_ipv6_48_hash := ClientNetworkHasher().hash_client_ipv6_48_network(
                client_ip_address, salt=ip_hash_salt
            )
        ) is not None:
            await self.repository.lock_client_ip_hash(client_ipv6_48_hash)
            await self.raise_if_too_many_open_invoices(
                Invoice.client_ipv6_48_hash == client_ipv6_48_hash,
                maximum_open_invoices=self.invoice_settings.maximum_open_invoices_per_ipv6_48,
            )
        return client_ip_hash, client_ipv6_48_hash

    async def raise_if_too_many_open_invoices(
        self, client_network_condition: ColumnElement[bool], *, maximum_open_invoices: int
    ) -> None:
        """``Retry-After`` is the moment the network's first open invoice closes by the clock plus one watcher tick, so a
        signed-out maker (who cannot cancel) is told when a slot frees up (UX-026, 2026-10-11). Without such a clock there
        is no honest time, so no ``Retry-After`` (RFC 6585 section 4 makes it optional)."""
        if await self.repository.count_open_invoices(client_network_condition) < maximum_open_invoices:
            return
        headers: dict[str, str] | None = None
        if (closes_at := await self.repository.find_soonest_clock_close(client_network_condition)) is not None:
            seconds_until_close = math.ceil((closes_at - datetime.now(UTC)).total_seconds())
            headers = {"Retry-After": str(max(0, seconds_until_close) + WATCHER_CLOSE_MARGIN_SECONDS)}
        raise HTTPException(
            status_code=HTTPStatus.TOO_MANY_REQUESTS, detail=RequestErrorCode.TOO_MANY_OPEN_INVOICES, headers=headers
        )

    async def admit_public_invoice_on_chains(
        self, new_invoice: NewInvoice, *, chain_keys: list[str], creation_channel: InvoiceCreationChannel
    ) -> None:
        """Raises for a public invoice (signed out, or a quantity link's payer) while any chain it offers already has
        ``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN`` open public invoices; any other invoice passes. No lock, since every payer on that chain would have to
        wait in one line for it."""
        is_public_invoice = new_invoice.account_id is None or new_invoice.payment_link_id is not None
        if creation_channel is not InvoiceCreationChannel.WEB or not is_public_invoice:
            return
        maximum_open_public_invoices = self.invoice_settings.maximum_open_public_invoices_per_chain
        open_public_invoices_by_chain = await self.repository.count_open_public_invoices_by_chain(chain_keys)
        for chain_key, waiting_public_invoice_count in open_public_invoices_by_chain.items():
            if waiting_public_invoice_count < maximum_open_public_invoices:
                continue
            logger.warning(
                "Public invoice not made: the chain's public invoice capacity is reached",
                chain_key=chain_key,
                waiting_public_invoice_count=waiting_public_invoice_count,
            )
            raise HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail=RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED,
                headers={"Retry-After": str(PUBLIC_INVOICE_CAPACITY_RETRY_AFTER_SECONDS)},
            )

    # Where it is paid

    async def find_payment_target(
        self,
        new_invoice: NewInvoice,
        *,
        offered: dict[str, list[AssetConfiguration]],
        invoice_salt: bytes,
    ) -> tuple[InvoicePaymentTarget, dict[str, list[AssetConfiguration]]]:
        """Where the invoice is paid, and the offered chains that remain. On Monero that is a fresh subaddress. On EVM
        it is the deposit the factory predicts, or none yet while the payer still has to pick a chain."""
        first_chain = self.chains_service.get_chain(next(iter(offered)))
        match first_chain:
            case MoneroChainConfiguration():
                if new_invoice.account_id is None:
                    raise ValueError("an XMR invoice belongs to an account")
                # Nothing is swept on this kind, so no minimum sweep guards it: the 1 USD invoice minimum does, at the
                # live price, before a subaddress minor is taken.
                await self.raise_if_coin_amount_below_fiat_minimum(
                    new_invoice, chain_key=first_chain.key, asset=offered[first_chain.key][0]
                )
                # The wallet is the destination: an EVM `destination_address` (the payout address default) is not used.
                target = await self.allocate_monero_payment_target(new_invoice.account_id, chain=first_chain)
                return target, offered
            case _:
                return await self.find_evm_payment_target(new_invoice, offered=offered, invoice_salt=invoice_salt)

    async def raise_if_coin_amount_below_fiat_minimum(
        self, new_invoice: NewInvoice, *, chain_key: str, asset: AssetConfiguration
    ) -> None:
        """A price in a coin is worth at least ``MINIMUM_FIAT_INVOICE_AMOUNT`` USD at the live feed price, as a USD price
        is; 503 ``price_unavailable`` when no feed answers."""
        if new_invoice.currency in FiatCurrency:
            return
        prices = await self.price_quote_service.read_chain_prices(chain_key)
        if new_invoice.amount * prices.asset_prices_usd[asset.symbol] < MINIMUM_FIAT_INVOICE_AMOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_MINIMUM)

    async def find_evm_payment_target(
        self,
        new_invoice: NewInvoice,
        *,
        offered: dict[str, list[AssetConfiguration]],
        invoice_salt: bytes,
    ) -> tuple[InvoicePaymentTarget, dict[str, list[AssetConfiguration]]]:
        destination_address, passed_chains = await self.evm_deposit_service.check_destination(
            new_invoice.destination_address,
            chains=[self.chains_service.get_evm_chain(chain_key) for chain_key in offered],
            allow_contract_destination=new_invoice.allow_contract_destination,
            defaulted_chains=new_invoice.offer.defaulted_chains,
            session=self.repository.session,
        )
        # A chain left out of the defaults here may have been the first one.
        offered = {chain.key: offered[chain.key] for chain in passed_chains}
        match passed_chains:
            case [only_chain]:
                target = await self.evm_deposit_service.predict_deposit(
                    destination_address, chain=only_chain, invoice_salt=invoice_salt
                )
            case _:
                target = InvoicePaymentTarget(
                    deposit_address=None, destination_address=destination_address, latest_block_number=None
                )
        return target, offered

    async def allocate_monero_payment_target(
        self, account_id: int, *, chain: MoneroChainConfiguration
    ) -> InvoicePaymentTarget:
        """The next subaddress of the account's active wallet; it raises when there is no wallet, when too many
        subaddresses in a row were never paid, or when the scanner does not answer. The account's invoice lock comes
        before the wallet's row, and an error rolls the subaddress number back too, so none is wasted."""
        # The invoice keeps the receiver's number of confirmations as it is now, however the setting changes later.
        saved_by_chain = await self.account_preferences_service.find_saved_confirmations_final_by_chain(account_id)
        confirmations_final = saved_by_chain.get(chain.key) or chain.confirmations_final
        await self.repository.lock_account_invoice_creation(account_id)
        if (wallet := await self.monero_wallet_service.find_active_wallet(account_id, chain_key=chain.key)) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=MoneroWalletErrorCode.MONERO_WALLET_MISSING)
        last_received_minor = await self.repository.find_last_received_subaddress_minor(wallet.id)
        allocation = await self.monero_wallet_service.allocate_invoice_subaddress_minor(
            account_id, chain_key=chain.key, last_received_minor=last_received_minor
        )
        if allocation.monero_wallet_id != wallet.id:
            # The wallet changed between the read and the row lock: the gap was counted on the old one.
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=MoneroWalletErrorCode.MONERO_WALLET_CHANGE_CONFLICT
            )
        subaddress = await self.monero_wallet_service.derive_invoice_subaddress(allocation)
        return InvoicePaymentTarget(
            deposit_address=subaddress,
            destination_address=allocation.primary_address,
            latest_block_number=None,
            monero_wallet_id=allocation.monero_wallet_id,
            subaddress_minor=allocation.subaddress_minor,
            confirmations_final=confirmations_final,
        )

    # The row

    async def find_payment_terms_by_chain(
        self, new_invoice: NewInvoice, *, chain_keys: list[str]
    ) -> dict[str, InvoicePaymentTerms]:
        """Each offered chain's payment window and shortfall: the account's saved
        defaults are read only when the maker left a term out, and never for a signed-out invoice."""
        saved_lifetime_seconds_by_chain: dict[str, int] = {}
        saved_accuracy_percent_by_chain: dict[str, Decimal] = {}
        if new_invoice.account_id is not None and (
            new_invoice.lifetime_seconds is None or new_invoice.accuracy_percent is None
        ):
            saved_payment_terms = await self.account_preferences_service.find_saved_invoice_payment_terms_by_chain(
                new_invoice.account_id
            )
            saved_lifetime_seconds_by_chain = saved_payment_terms.lifetime_seconds_by_chain
            saved_accuracy_percent_by_chain = saved_payment_terms.accuracy_percent_by_chain
        return self.invoice_offers.resolve_payment_terms_by_chain(
            new_invoice,
            chain_keys=chain_keys,
            saved_lifetime_seconds_by_chain=saved_lifetime_seconds_by_chain,
            saved_accuracy_percent_by_chain=saved_accuracy_percent_by_chain,
        )

    def build_new_invoice_row(
        self,
        new_invoice: NewInvoice,
        *,
        invoice_id: str,
        offered_assets: dict[str, list[AssetConfiguration]],
        invoice_salt: bytes,
        payment_target: InvoicePaymentTarget,
        client_ip_hash: str | None,
        client_ipv6_48_hash: str | None,
        payment_terms_by_chain: dict[str, InvoicePaymentTerms],
    ) -> Invoice:
        """The row of a new invoice, ``awaiting_payment`` with one coin on one chain and ``awaiting_asset`` otherwise.
        Until the payer picks, ``chain_key`` and ``assets`` are just the first offered chain's, and the API never shows
        them."""
        is_fiat = new_invoice.currency in FiatCurrency
        payment_terms = self.invoice_offers.find_payment_terms_while_choosing(payment_terms_by_chain)
        chain_key, assets = next(iter(offered_assets.items()))
        single_asset = self.invoice_offers.find_single_asset(offered_assets)
        crypto_amount_base_units = (
            None if is_fiat else BaseUnitConverter().to_base_units(new_invoice.amount, decimals=assets[0].decimals)
        )
        return Invoice(
            id=invoice_id,
            chain_key=chain_key,
            status=InvoiceStatus.AWAITING_PAYMENT if single_asset else InvoiceStatus.AWAITING_ASSET,
            partial=False,
            late_payment=False,
            sweep_blocked=False,
            assets=[asset.symbol for asset in assets],
            offered_assets_by_chain={
                offered_chain_key: [asset.symbol for asset in offered_chain_assets]
                for offered_chain_key, offered_chain_assets in offered_assets.items()
            },
            asset_symbol=single_asset.symbol if single_asset else None,
            invoice_salt=invoice_salt,
            deposit_address=payment_target.deposit_address,
            destination_address=payment_target.destination_address,
            monero_wallet_id=payment_target.monero_wallet_id,
            subaddress_minor=payment_target.subaddress_minor,
            confirmations_final=payment_target.confirmations_final,
            fiat_currency=new_invoice.currency if is_fiat else None,
            fiat_amount=new_invoice.amount.quantize(Decimal("0.01")) if is_fiat else None,
            crypto_amount_base_units=crypto_amount_base_units,
            amount_due_base_units=crypto_amount_base_units,
            received_base_units=0,
            credited_fiat_amount=Decimal(0),
            excess_base_units=0,
            latest_gross_base_units=0,
            latest_balance_base_units=0,
            latest_reading_block_number=payment_target.latest_block_number,
            note=new_invoice.note,
            account_id=new_invoice.account_id,
            client_ip_hash=client_ip_hash,
            client_ipv6_48_hash=client_ipv6_48_hash,
            order_id=new_invoice.order_id,
            private_metadata=new_invoice.metadata,
            payment_link_id=new_invoice.payment_link_id,
            invoice_schedule_id=new_invoice.invoice_schedule_id,
            invoice_schedule_period_start=new_invoice.invoice_schedule_period_start,
            return_url=new_invoice.return_url,
            success_url=new_invoice.success_url,
            callback_url=new_invoice.callback_url,
            lifetime_seconds=payment_terms.lifetime_seconds,
            accuracy_percent=payment_terms.accuracy_percent,
            payment_terms_by_chain=self.invoice_offers.present_payment_terms_by_chain(payment_terms_by_chain),
            expires_at=datetime.now(UTC) + timedelta(seconds=payment_terms.lifetime_seconds),
            underpaid_open_until=new_invoice.underpaid_open_until,
        )

    def log_invoice_created(self, invoice: Invoice) -> None:
        """``recover-deposit --from-log`` finds an EVM deposit again from this line, by its ``operation``, if Postgres
        is lost. A Monero invoice logs ids only: a subaddress ties a payer to a receiver's wallet."""
        if invoice.monero_wallet_id is not None:
            logger.info(
                "Invoice created",
                operation="invoice_create",
                invoice_id=invoice.id,
                chain_key=invoice.chain_key,
                monero_wallet_id=invoice.monero_wallet_id,
                subaddress_minor=invoice.subaddress_minor,
            )
            return
        logger.info(
            "Invoice created",
            operation="invoice_create",
            invoice_id=invoice.id,
            chain_key=invoice.chain_key,
            deposit_address=invoice.deposit_address,
            destination_address=invoice.destination_address,
        )

    async def quote_whole_amount(self, invoice: Invoice, *, asset: AssetConfiguration) -> None:
        """The invoice's whole fiat amount quoted in ``asset`` on the invoice's chain; 503
        ``price_unavailable`` for a stale feed or a down sequencer, before anything is shown. Nothing for a coin price."""
        if invoice.fiat_currency is None or invoice.fiat_amount is None:
            return
        quote = await self.price_quote_service.create_quote(
            invoice.id,
            chain_key=invoice.chain_key,
            asset=asset,
            fiat_currency=invoice.fiat_currency,
            fiat_amount=invoice.fiat_amount,
            lifetime_seconds=invoice.lifetime_seconds,
        )
        self.invoice_offers.raise_if_below_minimum_sweep(quote.amount_base_units, asset=asset)
        invoice.amount_due_base_units = quote.amount_base_units

    # The payer's pick

    def raise_unless_awaiting_asset(self, invoice: Invoice, *, now: datetime) -> None:
        # An expired or cancelled one gets its own reason (2026-10-11: an expired picker was told the asset was set);
        # one past `expires_at` that the watcher has not closed yet counts as expired, so a pick cannot revive it.
        if invoice.status == InvoiceStatus.CANCELLED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_CANCELLED)
        if invoice.status == InvoiceStatus.EXPIRED or (
            invoice.status == InvoiceStatus.AWAITING_ASSET
            and self.invoice_rules.is_unpaid_past_expiry(invoice, moment=now)
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_EXPIRED)
        if invoice.status != InvoiceStatus.AWAITING_ASSET:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.ASSET_ALREADY_PICKED)

    async def choose_asset(self, invoice: Invoice, *, chain_key: str | None, asset_symbol: str) -> None:
        """The payer's pick, once and for good, of the locked ``awaiting_asset`` invoice's (chain, asset) pair. It starts
        the quote and the lifetime, and moves the invoice onto the chosen chain (``chain_key`` and ``assets`` were the
        first offered chain's)."""
        now = datetime.now(UTC)
        self.raise_unless_awaiting_asset(invoice, now=now)
        offered_assets_by_chain = {
            offered_chain_key: asset_symbols
            for offered_chain_key, asset_symbols in self.invoice_rules.get_offered_assets_by_chain(invoice).items()
            if offered_chain_key in self.chains_service.chains_by_key
        }
        chosen_chain_key, chosen_symbol = self.invoice_offers.find_offered_pair(
            offered_assets_by_chain, chain_key=chain_key, asset_symbol=asset_symbol
        )
        asset = self.chains_service.get_asset(chosen_chain_key, symbol=chosen_symbol)
        chosen_chain_payment_terms = self.invoice_offers.find_chosen_chain_payment_terms(
            invoice, chain_key=chosen_chain_key
        )
        # A Monero invoice has its subaddress from the start, so a chain without a deposit yet is an EVM one.
        deposit_chain = self.chains_service.get_evm_chain(chosen_chain_key) if invoice.deposit_address is None else None
        if deposit_chain is not None and deposit_chain.key not in self.wiring.factory_clients:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        invoice.lifetime_seconds = chosen_chain_payment_terms.lifetime_seconds
        invoice.accuracy_percent = chosen_chain_payment_terms.accuracy_percent
        invoice.chain_key = chosen_chain_key
        invoice.assets = list(offered_assets_by_chain[chosen_chain_key])
        invoice.asset_symbol = asset.symbol
        invoice.status = InvoiceStatus.AWAITING_PAYMENT
        invoice.expires_at = now + timedelta(seconds=invoice.lifetime_seconds)
        if deposit_chain is not None:
            await self.derive_deposit(invoice, chain=deposit_chain)
        # Quote queries may autoflush the invoice: its chosen asset must already have its deposit for the database
        # constraint. An error in the quote still rolls the whole selection back in the request transaction.
        await self.quote_whole_amount(invoice, asset=asset)

    async def derive_deposit(self, invoice: Invoice, *, chain: EVMChainConfiguration) -> None:
        """The chosen chain's deposit clone for the invoice's unchanged salt and fixed destination; the watcher reads
        from the block it was predicted at."""
        predicted = await self.evm_deposit_service.predict_deposit(
            invoice.destination_address, chain=chain, invoice_salt=invoice.invoice_salt
        )
        invoice.deposit_address = predicted.deposit_address
        invoice.latest_reading_block_number = predicted.latest_block_number
        # ``recover-deposit --from-log`` finds the deposit again from this line, by its ``operation``.
        logger.info(
            "Invoice deposit derived at the payer's pick",
            operation="invoice_deposit_derive",
            invoice_id=invoice.id,
            chain_key=chain.key,
            deposit_address=predicted.deposit_address,
            destination_address=predicted.destination_address,
        )
