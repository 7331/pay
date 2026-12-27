from app.payments.invoices.errors import InvoiceStateError
from app.payments.invoices.tables import Invoice


class InvoiceFactsService:
    """Answers what an invoice row implies: the chains and coins it offers, and the deposit it is paid at."""

    def get_offered_assets_by_chain(self, invoice: Invoice) -> dict[str, list[str]]:
        """The invoice's offered chains and coins; a row from before migration 0027 offers its own chain and coins."""
        return invoice.offered_assets_by_chain or {invoice.chain_key: list(invoice.assets)}

    def require_deposit_address(self, invoice: Invoice) -> str:
        """The deposit of an invoice whose coin is picked, which always has one (``ck_invoices_asset_symbol_requires_
        deposit_address``); refused for one still waiting for its pick."""
        if invoice.deposit_address is None:
            raise InvoiceStateError("the invoice has no payment address yet; pick a coin first")
        return invoice.deposit_address
