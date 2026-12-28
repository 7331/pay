from datetime import datetime
from http import HTTPStatus

from fastapi import HTTPException

from app.payments.invoices.enums import InvoiceErrorCode, InvoiceStatus
from app.payments.invoices.tables import Invoice


class InvoiceFactsService:
    """Answers what an invoice row implies: the chains and coins it offers, the deposit it is paid at,
    and which of its deadlines passed."""

    def is_unpaid_past_expiry(self, invoice: Invoice, *, moment: datetime) -> bool:
        return (
            invoice.status in {InvoiceStatus.AWAITING_ASSET, InvoiceStatus.AWAITING_PAYMENT}
            and invoice.expires_at is not None
            and invoice.expires_at <= moment
        )

    def is_underpaid_past_top_up_deadline(self, invoice: Invoice, *, moment: datetime) -> bool:
        return (
            invoice.status == InvoiceStatus.UNDERPAID
            and invoice.underpaid_open_until is not None
            and invoice.underpaid_open_until <= moment
        )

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
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.ASSET_NOT_PICKED)
        return invoice.deposit_address
