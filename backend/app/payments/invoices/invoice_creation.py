"""Makes an invoice (PLAN.md sections 3, 4, 14 and 15). With one chain it has its deposit address at once, and with
several it gets one when the payer picks, but the destination is already checked on every chain here."""

from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException
import httpx
import structlog

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import Multicall3Result
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    EVMChainConfiguration,
    MoneroChainConfiguration,
)
from app.payments.chains.service import ChainsService
from app.payments.invoices.creation_channel_facts_service import CreationChannelFactsService
from app.payments.invoices.creation_limits import InvoiceCreationLimits
from app.payments.invoices.deposit_salts import InvoiceSaltDeriver
from app.payments.invoices.enums import InvoiceCreationChannel, InvoiceErrorCode, InvoiceStatus
from app.payments.invoices.evm_deposit_targets import EVMDepositTargets
from app.payments.invoices.invoice_amount_rules import MINIMUM_FIAT_INVOICE_AMOUNT, InvoiceAmountRules
from app.payments.invoices.invoice_payment_terms import InvoicePaymentTermsResolver
from app.payments.invoices.models import InvoicePaymentTerms, NewInvoice
from app.payments.invoices.monero_invoice_creation import MoneroPaymentTargetAllocator
from app.payments.invoices.new_invoice_rows import InvoicePaymentTarget, NewInvoiceRowBuilder
from app.payments.invoices.offered_chains import FIAT_CURRENCIES, OfferedChainsResolver
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import Invoice
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.monero_wallets.service import MoneroWalletService
from app.payments.price_quotes.service import PriceQuoteService
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import PublicIDGenerator

logger = structlog.get_logger(__name__)


class InvoiceCreation:
    def __init__(
        self,
        *,
        repository: InvoiceRepository,
        wiring: InvoiceWiring,
        price_quote_service: PriceQuoteService,
        monero_wallet_service: MoneroWalletService,
        creation_limits: InvoiceCreationLimits,
        evm_deposit_targets: EVMDepositTargets,
        account_preferences_service: AccountPreferencesService,
    ) -> None:
        self.repository = repository
        self.wiring = wiring
        self.chains_service: ChainsService = wiring.chains_service
        self.price_quote_service = price_quote_service
        self.monero_wallet_service = monero_wallet_service
        self.creation_limits = creation_limits
        self.evm_deposit_targets = evm_deposit_targets
        self.account_preferences_service = account_preferences_service
        self.multicall3_codec = Multicall3Codec()
        self.invoice_amount_rules = InvoiceAmountRules()
        self.monero_payment_target_allocator = MoneroPaymentTargetAllocator(
            repository=repository, monero_wallet_service=monero_wallet_service
        )

    async def create_invoice(
        self, new_invoice: NewInvoice, *, client_ip_address: str | None, creation_channel: InvoiceCreationChannel
    ) -> Invoice:
        """Makes an invoice, or returns the one its ``order_id`` already has, unless ``replace_expired`` asks for a new
        one after that one expired unpaid. An account's invoices with an ``order_id``, by session, API token or schedule,
        are made one at a time, so a repeated one in a burst finds the first."""
        chains = [self.chains_service.get_chain(chain_key) for chain_key in dict.fromkeys(new_invoice.chain_keys)]
        self.raise_if_monero_chain_has_no_account(chains, account_id=new_invoice.account_id)
        is_capped_per_account = CreationChannelFactsService().is_capped_per_account(creation_channel)
        if is_capped_per_account and new_invoice.account_id is None:
            raise ValueError("an API token's or a schedule's invoice belongs to an account")
        if new_invoice.account_id is not None and (
            is_capped_per_account
            or new_invoice.order_id is not None
            # An XMR invoice takes this lock for its subaddress anyway. Here it always comes before the maker's
            # network's, so two requests never wait for each other.
            or any(chain in self.chains_service.monero_chains for chain in chains)
        ):
            await self.repository.lock_account_invoice_creation(new_invoice.account_id)
        order_invoice, refreshed_invoice = await self.find_order_invoice_or_refreshable_invoice(new_invoice)
        if order_invoice is not None:
            return order_invoice
        if new_invoice.callback_url is not None:
            await self.check_callback_url(new_invoice.callback_url, account_id=new_invoice.account_id)
        admitted_client_network = await self.creation_limits.admit_invoice_creation(
            new_invoice.account_id, client_ip_address=client_ip_address, creation_channel=creation_channel
        )
        offered = OfferedChainsResolver(self.chains_service).resolve_offered_assets(
            chain_keys=[chain.key for chain in chains],
            asset_symbols=new_invoice.assets,
            assets_by_chain=new_invoice.assets_by_chain,
            defaulted_chains=new_invoice.defaulted_chains,
        )
        await self.creation_limits.admit_public_invoice_on_chains(
            new_invoice, chain_keys=list(offered), creation_channel=creation_channel
        )
        is_fiat = new_invoice.currency in FIAT_CURRENCIES
        await self.check_invoice_amount_against_offer(new_invoice, offered=offered, is_fiat=is_fiat)
        invoice_id = PublicIDGenerator().generate_public_id("inv_")
        invoice_salt = InvoiceSaltDeriver().derive_invoice_salt(
            invoice_id, invoice_salt_seed=self.wiring.invoice_settings.invoice_salt_seed
        )
        payment_target, offered = await self.find_payment_target(
            new_invoice, offered=offered, invoice_salt=invoice_salt
        )
        # A chain left out of the defaults above may have been the first one.
        first_asset = next(iter(offered.values()))[0]
        invoice = NewInvoiceRowBuilder().build_new_invoice_row(
            new_invoice,
            invoice_id=invoice_id,
            offered_assets=offered,
            is_fiat=is_fiat,
            invoice_salt=invoice_salt,
            payment_target=payment_target,
            admitted_client_network=admitted_client_network,
            payment_terms_by_chain=await self.find_payment_terms_by_chain(new_invoice, chain_keys=list(offered)),
        )
        if not is_fiat:
            self.invoice_amount_rules.raise_if_below_minimum_sweep(
                invoice.amount_due_base_units or 0, asset=first_asset
            )
        if refreshed_invoice is not None:
            # The old row first: the order's one current invoice moves to the new row in this transaction.
            refreshed_invoice.refreshed_into_invoice_id = invoice.id
            await self.repository.session.flush()
            invoice.refreshed_from_invoice_id = refreshed_invoice.id
        await self.repository.insert_invoice(invoice)
        if invoice.asset_symbol is not None and is_fiat:
            await self.quote_whole_amount(invoice, asset=first_asset)
        self.log_invoice_created(invoice, payment_target=payment_target)
        if refreshed_invoice is not None:
            logger.info(
                "Expired invoice refreshed into a new one",
                invoice_id=invoice.id,
                refreshed_from_invoice_id=refreshed_invoice.id,
            )
        return invoice

    def raise_if_monero_chain_has_no_account(self, chains: list[ChainConfiguration], *, account_id: int | None) -> None:
        """An XMR invoice is paid to the account's Monero wallet, so a signed-out maker cannot offer a Monero chain."""
        for chain in chains:
            match chain:
                case MoneroChainConfiguration() if account_id is None:
                    raise HTTPException(
                        status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED
                    )
                case _:
                    pass

    async def find_order_invoice_or_refreshable_invoice(
        self, new_invoice: NewInvoice
    ) -> tuple[Invoice | None, Invoice | None]:
        """For an account's repeated ``order_id``: ``(the order's invoice to return, None)``, or ``(None, the order's
        expired invoice, locked)`` when ``replace_expired`` makes a new one in its place; ``(None, None)`` otherwise."""
        if new_invoice.order_id is None or new_invoice.account_id is None:
            return None, None
        existing = await self.repository.find_account_invoice_by_order_id(
            new_invoice.order_id, account_id=new_invoice.account_id
        )
        if existing is None:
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

    async def check_invoice_amount_against_offer(
        self, new_invoice: NewInvoice, *, offered: dict[str, list[AssetConfiguration]], is_fiat: bool
    ) -> None:
        """Refuses a crypto amount not in the one coin offered, an offered EVM chain with no deposit factory, a fiat
        amount with more than 2 decimals or below the minimum, and an XMR amount worth less than the minimum."""
        first_chain = self.chains_service.get_chain(next(iter(offered)))
        first_asset = offered[first_chain.key][0]
        if not is_fiat and (
            len(offered) != 1
            or len(offered[first_chain.key]) != 1
            or first_asset.symbol.casefold() != new_invoice.currency.casefold()
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET
            )
        for chain_key in offered:
            match self.chains_service.get_chain(chain_key):
                case EVMChainConfiguration() if chain_key not in self.wiring.factory_clients:
                    raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
                case _:
                    pass
        if is_fiat:
            self.invoice_amount_rules.raise_if_fiat_amount_is_invalid(new_invoice.amount)
            return
        match first_chain:
            case MoneroChainConfiguration():
                # Nothing is swept on this kind, so no minimum sweep guards it: the 1 USD invoice minimum does, at the
                # live price, before a subaddress minor is taken.
                await self.raise_if_crypto_amount_below_fiat_minimum(
                    new_invoice.amount, chain_key=first_chain.key, asset=first_asset
                )
            case _:
                pass

    async def lock_refreshable_invoice(self, expired_invoice: Invoice) -> Invoice:
        """Locks the order's expired invoice until its replacement is saved, so two requests make one new invoice. It
        raises ``invoice_not_replaceable`` once any money reached the old one, because the payer could then pay twice. A
        payment that is not mined yet cannot be seen, so that one still lands on the old invoice as late money."""
        locked = await self.repository.find_invoice(expired_invoice.id, lock=True)
        if locked is None:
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
        """Whether the invoice's EVM deposit holds, at ``latest``, at least the minimum sweep amount of any coin its
        chain is configured with: one Multicall3 read, so money mined since the watcher's last pass still blocks a
        refresh. A failed balance call (a token without code on a fork) reads as nothing held. A Monero invoice, or an
        EVM one whose payer never picked a coin, has no deposit to read here."""
        chain = self.chains_service.get_chain(invoice.chain_key)
        if invoice.deposit_address is None:
            return False
        match chain:
            case EVMChainConfiguration():
                return await self.address_holds_sweepable_balance(invoice.deposit_address, chain=chain)
            case _:
                return False

    async def address_holds_sweepable_balance(self, deposit_address: str, *, chain: EVMChainConfiguration) -> bool:
        balance_calls = [
            self.multicall3_codec.encode_native_balance_call(deposit_address)
            if asset.token_address is None
            else self.multicall3_codec.encode_token_balance_call(asset.token_address, holder_address=deposit_address)
            for asset in chain.assets
        ]

        async def read_latest_balances(endpoint: EVMRPCEndpoint) -> list[Multicall3Result]:
            return await endpoint.aggregate3(balance_calls, block_hash=None)

        try:
            results = await self.wiring.rpc_clients[chain.key].call_with_failover(read_latest_balances)
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.SERVICE_UNAVAILABLE
            ) from error
        return any(
            result.succeeded
            and self.multicall3_codec.decode_uint256(result.return_data)
            >= AssetFactsService().get_minimum_sweep_base_units(asset)
            for asset, result in zip(chain.assets, results, strict=True)
        )

    async def check_callback_url(self, callback_url: str, *, account_id: int | None) -> None:
        """An account invoice's ``callback_url`` passes the account webhook's URL rules and needs the account's webhook
        secret to sign with (``InvoiceCallbackURLCheck``)."""
        callback_url_check = self.wiring.invoice_callback_url_check
        if account_id is None or callback_url_check is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CALLBACK_URL_NEEDS_ACCOUNT)
        await callback_url_check(self.repository.session).check_invoice_callback_url(
            account_id, callback_url=callback_url
        )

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
                return await self.find_monero_payment_target(new_invoice.account_id, chain=first_chain), offered
            case _:
                return await self.find_evm_payment_target(new_invoice, offered=offered, invoice_salt=invoice_salt)

    async def find_monero_payment_target(
        self, account_id: int | None, *, chain: MoneroChainConfiguration
    ) -> InvoicePaymentTarget:
        if account_id is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)
        # The wallet is the destination: an EVM `destination_address` (the payout address default) is not used.
        return await self.monero_payment_target_allocator.allocate_payment_target(
            account_id,
            chain_key=chain.key,
            confirmations_final=await self.find_confirmations_final(account_id, chain=chain),
        )

    async def find_evm_payment_target(
        self,
        new_invoice: NewInvoice,
        *,
        offered: dict[str, list[AssetConfiguration]],
        invoice_salt: bytes,
    ) -> tuple[InvoicePaymentTarget, dict[str, list[AssetConfiguration]]]:
        destination_address, passed_chains = await self.evm_deposit_targets.check_destination_on_offered_chains(
            new_invoice.destination_address,
            chains=[self.chains_service.get_evm_chain(chain_key) for chain_key in offered],
            allow_contract_destination=new_invoice.allow_contract_destination,
            defaulted_chains=new_invoice.defaulted_chains,
        )
        passed_chain_keys = {chain.key for chain in passed_chains}
        offered = {chain_key: assets for chain_key, assets in offered.items() if chain_key in passed_chain_keys}
        if len(offered) == 1:
            predicted = await self.evm_deposit_targets.predict_deposit(
                destination_address, chain=passed_chains[0], invoice_salt=invoice_salt
            )
            return (
                InvoicePaymentTarget(
                    deposit_address=predicted.deposit_address,
                    destination_address=predicted.destination_address,
                    latest_block_number=predicted.latest_block_number,
                ),
                offered,
            )
        return (
            InvoicePaymentTarget(
                deposit_address=None, destination_address=destination_address, latest_block_number=None
            ),
            offered,
        )

    async def find_payment_terms_by_chain(
        self, new_invoice: NewInvoice, *, chain_keys: list[str]
    ) -> dict[str, InvoicePaymentTerms]:
        """Each offered chain's payment window and shortfall (``invoice_payment_terms.py``): the account's saved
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
        return InvoicePaymentTermsResolver().resolve_payment_terms_by_chain(
            new_invoice,
            chain_keys=chain_keys,
            saved_lifetime_seconds_by_chain=saved_lifetime_seconds_by_chain,
            saved_accuracy_percent_by_chain=saved_accuracy_percent_by_chain,
        )

    async def find_confirmations_final(self, account_id: int, *, chain: MoneroChainConfiguration) -> int:
        """The confirmations a new XMR invoice of this account on this chain counts final at: the receiver's saved
        number, else the chain's ``chains.toml`` default. The invoice keeps whichever it was made
        with."""
        saved_by_chain = await self.account_preferences_service.find_saved_confirmations_final_by_chain(account_id)
        return saved_by_chain.get(chain.key) or chain.confirmations_final

    def log_invoice_created(self, invoice: Invoice, *, payment_target: InvoicePaymentTarget) -> None:
        """``recover-deposit --from-log`` finds an EVM deposit again from this line, by its ``operation``, if Postgres
        is lost. A Monero invoice logs ids only: a subaddress ties a payer to a receiver's wallet."""
        match self.chains_service.get_chain(invoice.chain_key):
            case MoneroChainConfiguration():
                logger.info(
                    "Invoice created",
                    operation="invoice_create",
                    invoice_id=invoice.id,
                    chain_key=invoice.chain_key,
                    monero_wallet_id=payment_target.monero_wallet_id,
                    subaddress_minor=payment_target.subaddress_minor,
                )
            case _:
                logger.info(
                    "Invoice created",
                    operation="invoice_create",
                    invoice_id=invoice.id,
                    chain_key=invoice.chain_key,
                    deposit_address=payment_target.deposit_address,
                    destination_address=payment_target.destination_address,
                )

    async def raise_if_crypto_amount_below_fiat_minimum(
        self, amount: Decimal, *, chain_key: str, asset: AssetConfiguration
    ) -> None:
        """Refuses a crypto amount worth less than ``MINIMUM_FIAT_INVOICE_AMOUNT`` USD at the live feed price (the
        same refusal a USD amount meets); 503 ``price_unavailable`` when no feed answers."""
        prices = await self.price_quote_service.read_chain_prices(chain_key)
        if amount * prices.asset_prices_usd[asset.symbol] < MINIMUM_FIAT_INVOICE_AMOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_MINIMUM)

    async def quote_whole_amount(self, invoice: Invoice, *, asset: AssetConfiguration) -> None:
        """The invoice's whole fiat amount quoted in ``asset`` on the invoice's chain; refused (503 ``price_unavailable``
        for a stale feed or a down sequencer) before anything is shown."""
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
        self.invoice_amount_rules.raise_if_below_minimum_sweep(quote.amount_base_units, asset=asset)
        invoice.amount_due_base_units = quote.amount_base_units
