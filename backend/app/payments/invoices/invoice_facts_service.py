from app.payments.invoices.tables import Invoice
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode


class InvoiceFactsService:
    """Answers what an invoice row implies: the chains and coins it offers, and the deposit it is paid at."""

    def get_offered_assets_by_chain(self, invoice: Invoice) -> dict[str, list[str]]:
        """The invoice's offered chains and coins; a row from before migration 0027 offers its own chain and coins."""
        return self.put_first_chain_first(
            invoice.offered_assets_by_chain or {invoice.chain_key: list(invoice.assets)},
            first_chain_key=invoice.chain_key,
        )

    def put_first_chain_first(
        self, offered_assets_by_chain: dict[str, list[str]], *, first_chain_key: str
    ) -> dict[str, list[str]]:
        """The maker's first chain ahead of the others: a jsonb column sorts its keys, so ``arbitrum`` offered before
        ``polygon`` would read back after it. The row's ``chain_key`` is that first chain until a payer picks one."""
        return dict(sorted(offered_assets_by_chain.items(), key=lambda offered: offered[0] != first_chain_key))

    def require_deposit_address(self, invoice: Invoice) -> str:
        """The deposit of an invoice whose coin is picked, which always has one (``ck_invoices_asset_symbol_requires_
        deposit_address``); refused for one still waiting for its pick."""
        if invoice.deposit_address is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.INVOICE_STATE_CONFLICT, message="the invoice has no payment address yet; pick a coin first"
            )
        return invoice.deposit_address
