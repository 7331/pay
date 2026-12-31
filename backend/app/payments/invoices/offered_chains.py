"""What an invoice, a quantity link or a schedule offers: its chains and coins, its amount and each chain's payment
terms. Monero is always offered alone, since it needs the receiver's view key."""

from collections.abc import Mapping
from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException
from pydantic import JsonValue

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import (
    DEFAULT_ACCURACY_PERCENT,
    DEFAULT_INVOICE_LIFETIME_SECONDS,
    AssetConfiguration,
    ChainConfiguration,
)
from app.payments.chains.service import get_minimum_sweep_base_units
from app.payments.invoices.enums import FiatCurrency, InvoiceErrorCode
from app.payments.invoices.models import InvoiceOffer, InvoicePaymentTerms, NewInvoice
from app.payments.invoices.tables import Invoice
from app.payments.invoices.wiring import InvoiceWiring
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.enums import RequestErrorCode

# The smallest fiat invoice is 1 USD; a EUR one is at least 1 EUR.
MINIMUM_FIAT_INVOICE_AMOUNT = Decimal("1.00")


class InvoiceOffers:
    """Reads an offer from a request, checks it, and finds the pair a payer picked in it. A chain the maker named must
    have one of the coins, while a chain we filled in for them is simply left out."""

    def __init__(self, wiring: InvoiceWiring) -> None:
        self.wiring = wiring
        self.chains_service = wiring.chains_service
        self.chain_facts_service = ChainFactsService()

    # The chains and coins

    def list_invoiceable_evm_chain_keys(self) -> list[str]:
        """The enabled EVM chains with a deployed factory, in ``PAY_ENABLED_CHAINS`` order (signed-out invoices stay
        EVM): the chains `/`'s one-tap invoices offer."""
        if not self.chains_service.evm_chains:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        chain_keys = [chain.key for chain in self.chains_service.evm_chains if chain.key in self.wiring.factory_clients]
        if not chain_keys:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        return chain_keys

    def resolve_requested_assets(
        self,
        accepted_assets: dict[str, list[str] | None] | None,
        *,
        accepted_asset_symbols_by_chain: dict[str, list[str]],
    ) -> Mapping[str, list[str] | None]:
        """The networks ``accepted_assets`` names, in its order, or without it every enabled EVM chain with a factory. One
        the account turned off (it accepts no coin there) is an error when named and left out when not."""
        turned_off_chain_keys = {
            chain_key for chain_key, asset_symbols in accepted_asset_symbols_by_chain.items() if not asset_symbols
        }
        if accepted_assets is not None:
            if not turned_off_chain_keys.isdisjoint(accepted_assets):
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_TURNED_OFF)
            return accepted_assets
        if not (
            chain_keys := [
                chain_key
                for chain_key in self.list_invoiceable_evm_chain_keys()
                if chain_key not in turned_off_chain_keys
            ]
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_TURNED_OFF)
        return dict.fromkeys(chain_keys)

    def resolve_public_invoice_offer(
        self,
        accepted_assets: dict[str, list[str] | None] | None,
        *,
        accepted_asset_symbols_by_chain: dict[str, list[str]],
    ) -> InvoiceOffer:
        """A public invoice's: a network with no coins of its own (null) takes every coin it lists. Signed out
        ``accepted_asset_symbols_by_chain`` is empty."""
        requested_assets_by_chain = self.resolve_requested_assets(
            accepted_assets, accepted_asset_symbols_by_chain=accepted_asset_symbols_by_chain
        )
        return InvoiceOffer(
            chain_keys=list(requested_assets_by_chain),
            defaulted_chains=accepted_assets is None,
            assets=self.list_every_asset_symbol(
                chain_keys=[
                    chain_key for chain_key, asset_symbols in requested_assets_by_chain.items() if asset_symbols is None
                ]
            ),
            assets_by_chain={
                chain_key: asset_symbols
                for chain_key, asset_symbols in requested_assets_by_chain.items()
                if asset_symbols is not None
            },
        )

    def resolve_account_invoice_offer(
        self,
        accepted_assets: dict[str, list[str] | None] | None,
        *,
        currency: str,
        accepted_asset_symbols_by_chain: dict[str, list[str]],
    ) -> InvoiceOffer:
        """A network with no coins of its own (null) takes the account's saved ones for a fiat price and the price's own
        coin for a coin price, so a price alone makes an invoice. ``currency`` is upper case."""
        requested_assets_by_chain = self.resolve_requested_assets(
            accepted_assets, accepted_asset_symbols_by_chain=accepted_asset_symbols_by_chain
        )
        assets_by_chain: dict[str, list[str]] = {}
        shared_assets: list[str] = []
        for chain_key, requested_assets in requested_assets_by_chain.items():
            if requested_assets is not None:
                assets_by_chain[chain_key] = requested_assets
            elif currency not in FiatCurrency:
                shared_assets = [currency]
            elif chain_key in accepted_asset_symbols_by_chain:
                assets_by_chain[chain_key] = accepted_asset_symbols_by_chain[chain_key]
        return InvoiceOffer(
            chain_keys=list(requested_assets_by_chain),
            defaulted_chains=accepted_assets is None,
            assets=shared_assets,
            assets_by_chain=assets_by_chain or None,
        )

    def list_every_asset_symbol(self, *, chain_keys: list[str]) -> list[str]:
        """Every coin of the chains, each symbol once, in chain order."""
        return list(
            dict.fromkeys(
                asset.symbol for chain_key in chain_keys for asset in self.chains_service.get_chain(chain_key).assets
            )
        )

    def resolve_offered_assets(self, offer: InvoiceOffer) -> dict[str, list[AssetConfiguration]]:
        """Each offered chain's coins, in the offer's order. A chain named in ``assets_by_chain`` takes exactly that list
        (each coin must exist there, at least one); any other takes the coins of ``assets`` it lists (case-insensitive, a
        repeat dropped, first mention kept). Every EVM chain among them has a deposit factory."""
        if not offer.assets and not offer.assets_by_chain:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.NO_ASSET_PICKED)
        chains = [self.chains_service.get_chain(chain_key) for chain_key in dict.fromkeys(offer.chain_keys)]
        self.check_offered_chains_combination(chains, offer=offer)
        offered: dict[str, list[AssetConfiguration]] = {}
        for chain in chains:
            if chain_assets := self.select_offered_chain_assets(
                chain=chain,
                offer=offer,
                is_only_chain=len(chains) == 1,
            ):
                offered[chain.key] = list(chain_assets.values())
            elif not offer.defaulted_chains:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)
        if not offered:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.NO_ASSET_PICKED)
        if any(
            chain.key in offered and chain.key not in self.wiring.factory_clients
            for chain in self.chains_service.evm_chains
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        return offered

    def check_offered_chains_combination(self, chains: list[ChainConfiguration], *, offer: InvoiceOffer) -> None:
        """Raises for Monero beside another chain and (with several chains) for a shared coin that none of the chains without
        their own list has."""
        if len(chains) > 1 and any(chain in self.chains_service.monero_chains for chain in chains):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.MONERO_WITH_OTHER_CHAINS)
        shared_chains = [
            chain for chain in chains if not offer.assets_by_chain or chain.key not in offer.assets_by_chain
        ]
        if len(chains) > 1 and shared_chains:
            for symbol in offer.assets:
                if not any(self.chain_facts_service.find_asset(chain, symbol=symbol) for chain in shared_chains):
                    raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)

    def select_offered_chain_assets(
        self,
        *,
        chain: ChainConfiguration,
        offer: InvoiceOffer,
        is_only_chain: bool,
    ) -> dict[str, AssetConfiguration]:
        """One chain's coins by symbol: its own ``assets_by_chain`` list (each must exist, at least one), else on the only
        chain every shared coin (each must exist), else the shared coins this chain has."""
        if offer.assets_by_chain and chain.key in offer.assets_by_chain:
            chain_assets = {
                asset.symbol: asset
                for asset in (
                    self.chains_service.get_asset(chain.key, symbol=symbol)
                    for symbol in offer.assets_by_chain[chain.key]
                )
            }
            if not chain_assets:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.NO_ASSET_PICKED)
            return chain_assets
        if is_only_chain:
            return {
                asset.symbol: asset
                for asset in (self.chains_service.get_asset(chain.key, symbol=symbol) for symbol in offer.assets)
            }
        return {
            asset.symbol: asset
            for symbol in offer.assets
            if (asset := self.chain_facts_service.find_asset(chain, symbol=symbol)) is not None
        }

    def find_offered_pair(
        self, offered_assets_by_chain: dict[str, list[str]], *, chain_key: str | None, asset_symbol: str
    ) -> tuple[str, str]:
        """The one (chain key, asset symbol) the request names among the offered pairs. The coin matches
        case-insensitively; ``chain_key`` may be left out only when the coin is offered on one chain."""
        if chain_key is not None and chain_key not in offered_assets_by_chain:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        candidates = [
            (offered_chain_key, offered_symbol)
            for offered_chain_key, offered_symbols in offered_assets_by_chain.items()
            if chain_key is None or offered_chain_key == chain_key
            for offered_symbol in offered_symbols
            if offered_symbol.casefold() == asset_symbol.casefold()
        ]
        if not candidates:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)
        if len(candidates) > 1:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CHAIN_REQUIRED)
        return candidates[0]

    # The amount

    def raise_if_amount_is_invalid(
        self, amount: Decimal, *, currency: str, offered: dict[str, list[AssetConfiguration]]
    ) -> None:
        """A fiat amount has at most 2 decimals and is at least ``MINIMUM_FIAT_INVOICE_AMOUNT``. A coin amount names the
        one coin offered and is at least its minimum sweep."""
        if currency in FiatCurrency:
            if amount != amount.quantize(Decimal("0.01")):
                # It was rounded silently before (1.005 USD became 1.00, 2026-10-09).
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS
                )
            if amount < MINIMUM_FIAT_INVOICE_AMOUNT:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_MINIMUM)
            return
        if (asset := self.find_single_asset(offered)) is None or asset.symbol.casefold() != currency.casefold():
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET
            )
        self.raise_if_below_minimum_sweep(
            BaseUnitConverter().to_base_units(amount, decimals=asset.decimals), asset=asset
        )

    def raise_if_below_minimum_sweep(self, amount_due_base_units: int, *, asset: AssetConfiguration) -> None:
        """An invoice for less than the asset's minimum sweep amount would cost more gas to sweep than it brings."""
        if amount_due_base_units < get_minimum_sweep_base_units(asset):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM)

    def find_single_asset(self, offered: dict[str, list[AssetConfiguration]]) -> AssetConfiguration | None:
        """The one coin of the one chain offered; None while the payer has a chain or a coin to pick."""
        match list(offered.values()):
            case [[asset]]:
                return asset
            case _:
                return None

    # Each chain's payment window and accepted shortfall: the maker's value first, then the account's saved one, then the
    # server's. They are worked out once when the invoice is made, so changing your settings later moves no invoice.

    def resolve_payment_terms_by_chain(
        self,
        new_invoice: NewInvoice,
        *,
        chain_keys: list[str],
        saved_lifetime_seconds_by_chain: dict[str, int],
        saved_accuracy_percent_by_chain: dict[str, Decimal],
    ) -> dict[str, InvoicePaymentTerms]:
        """Each offered chain's terms, in the offer's order. The saved defaults are the account's (empty signed out)."""
        return {
            chain_key: InvoicePaymentTerms(
                lifetime_seconds=(
                    new_invoice.lifetime_seconds
                    if new_invoice.lifetime_seconds is not None
                    else saved_lifetime_seconds_by_chain.get(chain_key, DEFAULT_INVOICE_LIFETIME_SECONDS)
                ),
                accuracy_percent=(
                    new_invoice.accuracy_percent
                    if new_invoice.accuracy_percent is not None
                    else saved_accuracy_percent_by_chain.get(chain_key, DEFAULT_ACCURACY_PERCENT)
                ),
            )
            for chain_key in chain_keys
        }

    def find_payment_terms_while_choosing(
        self, payment_terms_by_chain: dict[str, InvoicePaymentTerms]
    ) -> InvoicePaymentTerms:
        """The terms a new invoice starts with: its one chain's, or with several the longest window and the first chain's
        shortfall."""
        first_chain_terms = next(iter(payment_terms_by_chain.values()))
        return InvoicePaymentTerms(
            lifetime_seconds=max(terms.lifetime_seconds for terms in payment_terms_by_chain.values()),
            accuracy_percent=first_chain_terms.accuracy_percent,
        )

    def present_payment_terms_by_chain(
        self,
        payment_terms_by_chain: dict[str, InvoicePaymentTerms],
    ) -> dict[str, dict[str, JsonValue]] | None:
        """The ``payment_terms_by_chain`` column: kept only when the payer still picks a chain; the shortfall as a decimal
        string, never a float."""
        if len(payment_terms_by_chain) < 2:
            return None
        return {
            chain_key: {
                "lifetime_seconds": terms.lifetime_seconds,
                "accuracy_percent": format(terms.accuracy_percent, "f"),
            }
            for chain_key, terms in payment_terms_by_chain.items()
        }

    def find_chosen_chain_payment_terms(self, invoice: Invoice, *, chain_key: str) -> InvoicePaymentTerms:
        """The terms the picked chain was offered with; the invoice's own on a row without per-chain terms (one chain, or
        made before migration 0037)."""
        if (
            invoice.payment_terms_by_chain is None
            or (saved_terms := invoice.payment_terms_by_chain.get(chain_key)) is None
        ):
            return InvoicePaymentTerms(
                lifetime_seconds=invoice.lifetime_seconds, accuracy_percent=invoice.accuracy_percent
            )
        return InvoicePaymentTerms(
            lifetime_seconds=int(str(saved_terms["lifetime_seconds"])),
            accuracy_percent=Decimal(str(saved_terms["accuracy_percent"])),
        )
