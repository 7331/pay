"""Where a new XMR invoice is paid (PLAN.md section 14): a fresh subaddress of the account's Monero wallet.

Lock order: the account's invoice-creation advisory lock (``InvoiceRepository.lock_account_invoice_creation``), then
the wallet row (``MoneroWalletService.allocate_invoice_subaddress_minor``); a quantity link's row and a client network's
advisory lock come before both (``create_invoice``). The gap guard counts from the highest minor of the wallet with an
output seen in a block, which only this domain knows (``monero_payments``). The subaddress comes from the sidecar; if
it does not answer, the raised error rolls the minor back with the rest of the transaction.
"""

from app.payments.invoices.new_invoice_rows import InvoicePaymentTarget
from app.payments.invoices.repository import InvoiceRepository
from app.payments.monero_wallets.service import MoneroWalletService
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode


class MoneroPaymentTargetAllocator:
    """Gives each new XMR invoice its own subaddress (module docstring), on the invoice's session."""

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
        """The next subaddress of the account's active wallet on the chain. ``monero_wallet_missing`` without a wallet,
        ``monero_lookahead_exhausted`` at the gap limit, ``monero_sidecar_unavailable`` when nothing derives it.
        ``confirmations_final`` is the count this invoice's outputs count final at, the receiver's setting or the chain
        default; the invoice keeps it however the setting changes later."""
        await self.repository.lock_account_invoice_creation(account_id)
        wallet = await self.monero_wallet_service.find_active_wallet(account_id, chain_key=chain_key)
        if wallet is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.MONERO_WALLET_MISSING, message="monero_wallet: set a Monero wallet in settings first"
            )
        last_received_minor = await self.repository.find_last_received_subaddress_minor(wallet.id)
        allocation = await self.monero_wallet_service.allocate_invoice_subaddress_minor(
            account_id, chain_key=chain_key, last_received_minor=last_received_minor
        )
        if allocation.monero_wallet_id != wallet.id:
            # The wallet changed between the read and the row lock: the gap was counted on the old one.
            raise ApiRefusalBuilder().build(
                ApiErrorCode.MONERO_WALLET_CHANGE_CONFLICT,
                message="monero_wallet: the Monero wallet changed while this invoice was made; try again",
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
