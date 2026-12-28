from app.payments.invoices.models import AccountInvoiceOffer
from app.payments.invoices.offered_chains import FIAT_CURRENCIES
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode


class AccountInvoiceOfferResolver:
    """Reads the chains and coins a request names, or leaves out, for an invoice, a quantity link or a schedule."""

    def resolve_account_invoice_offer(
        self,
        *,
        invoiceable_evm_chain_keys: list[str],
        chain: str | None,
        chains: list[str] | None,
        assets: list[str] | None,
        assets_by_chain: dict[str, list[str]] | None,
        currency: str,
        accepted_asset_symbols_by_chain: dict[str, list[str]],
    ) -> AccountInvoiceOffer:
        """What an account's invoice offers: with no network field every enabled EVM chain with a
        factory (``defaulted_chains``); with no coin field a fiat amount takes the account's saved coins on each chain and
        a coin amount its own coin, so ``amount`` and ``currency`` alone make an invoice. ``currency`` is upper case."""
        defaulted_chains = chain is None and chains is None and assets_by_chain is None
        chain_keys = (
            invoiceable_evm_chain_keys
            if defaulted_chains
            else self.read_requested_chain_keys(chain=chain, chains=chains, assets_by_chain=assets_by_chain)
        )
        offered_assets = assets or []
        offered_assets_by_chain = assets_by_chain
        if assets is None and assets_by_chain is None:
            if currency in FIAT_CURRENCIES:
                offered_assets_by_chain = {
                    chain_key: accepted_asset_symbols_by_chain[chain_key]
                    for chain_key in chain_keys
                    if chain_key in accepted_asset_symbols_by_chain
                }
            else:
                offered_assets = [currency]
        return AccountInvoiceOffer(
            chain_keys=chain_keys,
            defaulted_chains=defaulted_chains,
            assets=offered_assets,
            assets_by_chain=offered_assets_by_chain,
        )

    def read_requested_chain_keys(
        self, *, chain: str | None, chains: list[str] | None, assets_by_chain: dict[str, list[str]] | None = None
    ) -> list[str]:
        """``chain`` (one chain, as before) or ``chains`` (one or more), never both; with neither, the chains
        ``assets_by_chain`` names (the maker's exact per-chain ticks)."""
        if chain is not None and chains is not None:
            raise ApiRefusalBuilder().build(ApiErrorCode.VALIDATION_ERROR, message="chain: send either chain or chains")
        if chain is not None:
            return [chain]
        if chains is not None:
            return list(dict.fromkeys(chains))
        if assets_by_chain:
            return list(assets_by_chain)
        raise ApiRefusalBuilder().build(ApiErrorCode.VALIDATION_ERROR, message="chain: send either chain or chains")
