from app.payments.invoices.models import InvoiceOffer
from app.payments.invoices.offered_chains import FIAT_CURRENCIES


class AccountInvoiceOfferResolver:
    """Reads the chains and coins an account's request names, or leaves out, for an invoice, a quantity link or a
    schedule."""

    def resolve_account_invoice_offer(
        self,
        accepted_assets: dict[str, list[str] | None] | None,
        *,
        invoiceable_evm_chain_keys: list[str],
        currency: str,
        accepted_asset_symbols_by_chain: dict[str, list[str]],
    ) -> InvoiceOffer:
        """The networks ``accepted_assets`` names, in its order, or without it every enabled EVM chain with a factory
        (``defaulted_chains``). A network with no coins of its own (null) takes the account's saved ones for a fiat
        price and the price's own coin for a coin price, so a price alone makes an invoice. ``currency`` is upper
        case."""
        offered_chain_keys = invoiceable_evm_chain_keys if accepted_assets is None else list(accepted_assets)
        requested_assets_by_chain = accepted_assets or {}
        assets_by_chain: dict[str, list[str]] = {}
        shared_assets: list[str] = []
        for chain_key in offered_chain_keys:
            requested_assets = requested_assets_by_chain.get(chain_key)
            if requested_assets is not None:
                assets_by_chain[chain_key] = requested_assets
            elif currency not in FIAT_CURRENCIES:
                shared_assets = [currency]
            elif chain_key in accepted_asset_symbols_by_chain:
                assets_by_chain[chain_key] = accepted_asset_symbols_by_chain[chain_key]
        return InvoiceOffer(
            chain_keys=offered_chain_keys,
            defaulted_chains=accepted_assets is None,
            assets=shared_assets,
            assets_by_chain=assets_by_chain or None,
        )
