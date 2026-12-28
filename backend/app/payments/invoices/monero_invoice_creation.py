"""Gives a new XMR invoice its own subaddress of the account's wallet (PLAN.md section 14). The account's invoice lock
comes first, then the wallet row. If the scanner does not answer, the error rolls the subaddress number back too, so
none is wasted."""

from http import HTTPStatus

from fastapi import HTTPException

from app.payments.invoices.new_invoice_rows import InvoicePaymentTarget
from app.payments.invoices.repository import InvoiceRepository
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.payments.monero_wallets.service import MoneroWalletService


class MoneroPaymentTargetAllocator:
    """Gives each new XMR invoice its own subaddress, on the invoice's session."""

    def __init__(self, *, repository: InvoiceRepository, monero_wallet_service: MoneroWalletService) -> None:
        self.repository = repository
        self.monero_wallet_service = monero_wallet_service

    async def allocate_payment_target(
        self,
        account_id: int,
        *,
        chain_key: str,
        confirmations_final: int,
    ) -> InvoicePaymentTarget:
        """The next subaddress of the account's active wallet. It raises when there is no wallet, when too many
        subaddresses in a row were never paid, or when the scanner does not answer. The invoice keeps
        ``confirmations_final`` as it is now, however the setting changes later."""
        await self.repository.lock_account_invoice_creation(account_id)
        wallet = await self.monero_wallet_service.find_active_wallet(account_id, chain_key=chain_key)
        if wallet is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=MoneroWalletErrorCode.MONERO_WALLET_MISSING)
        last_received_minor = await self.repository.find_last_received_subaddress_minor(wallet.id)
        allocation = await self.monero_wallet_service.allocate_invoice_subaddress_minor(
            account_id, chain_key=chain_key, last_received_minor=last_received_minor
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
