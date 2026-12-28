"""The payer's pick of a coin and network (PLAN.md sections 4 and 15). The quote, the payment window and, with several
networks offered, the deposit address are settled at that moment for the network picked. A pick never changes: a second
tap gets an error."""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

from fastapi import HTTPException
import structlog

from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import EVMChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoices.enums import InvoiceErrorCode, InvoiceStatus
from app.payments.invoices.evm_deposit_targets import EVMDepositTargets
from app.payments.invoices.invoice_creation import InvoiceCreation
from app.payments.invoices.invoice_facts_service import InvoiceFactsService
from app.payments.invoices.invoice_payment_terms import InvoicePaymentTermsResolver
from app.payments.invoices.offered_pair_finder import OfferedPairFinder
from app.payments.invoices.tables import Invoice
from app.payments.invoices.wiring import InvoiceWiring

logger = structlog.get_logger(__name__)


class InvoiceAssetChoice:
    def __init__(
        self,
        *,
        wiring: InvoiceWiring,
        invoice_creation: InvoiceCreation,
        evm_deposit_targets: EVMDepositTargets,
    ) -> None:
        self.wiring = wiring
        self.chains_service: ChainsService = wiring.chains_service
        self.invoice_creation = invoice_creation
        self.evm_deposit_targets = evm_deposit_targets

    def raise_unless_awaiting_asset(self, invoice: Invoice, *, now: datetime) -> None:
        # An expired or cancelled one gets its own reason (2026-10-11: an expired picker was told the asset was set);
        # one past `expires_at` that the watcher has not closed yet counts as expired, so a pick cannot revive it.
        if invoice.status == InvoiceStatus.CANCELLED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_CANCELLED)
        if invoice.status == InvoiceStatus.EXPIRED or (
            invoice.status == InvoiceStatus.AWAITING_ASSET
            and invoice.expires_at is not None
            and invoice.expires_at <= now
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.INVOICE_EXPIRED)
        if invoice.status != InvoiceStatus.AWAITING_ASSET:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.ASSET_ALREADY_PICKED)

    async def choose_asset(self, invoice: Invoice, *, chain_key: str | None, asset_symbol: str) -> None:
        """Pick the (chain, asset) pair of the locked ``awaiting_asset`` invoice: starts its quote and its lifetime, and
        moves the invoice onto the chosen chain (``chain_key`` and ``assets`` were the first offered chain's)."""
        now = datetime.now(UTC)
        self.raise_unless_awaiting_asset(invoice, now=now)
        offered_assets_by_chain = {
            offered_chain_key: asset_symbols
            for offered_chain_key, asset_symbols in InvoiceFactsService().get_offered_assets_by_chain(invoice).items()
            if offered_chain_key in self.chains_service.chains_by_key
        }
        chosen_chain_key, chosen_symbol = OfferedPairFinder().find_offered_pair(
            offered_assets_by_chain, chain_key=chain_key, asset_symbol=asset_symbol
        )
        asset = self.chains_service.get_asset(chosen_chain_key, symbol=chosen_symbol)
        chosen_chain_payment_terms = InvoicePaymentTermsResolver().find_chosen_chain_payment_terms(
            invoice, chain_key=chosen_chain_key
        )
        invoice.lifetime_seconds = chosen_chain_payment_terms.lifetime_seconds
        invoice.accuracy_percent = chosen_chain_payment_terms.accuracy_percent
        invoice.chain_key = chosen_chain_key
        invoice.assets = list(offered_assets_by_chain[chosen_chain_key])
        invoice.asset_symbol = asset.symbol
        invoice.status = InvoiceStatus.AWAITING_PAYMENT
        invoice.expires_at = now + timedelta(seconds=invoice.lifetime_seconds)
        if invoice.deposit_address is None:
            await self.derive_deposit(invoice, chain=self.chains_service.get_evm_chain(chosen_chain_key))
        # Quote queries may autoflush the invoice: its chosen asset must already have its deposit for the database
        # constraint. Any quote refusal still rolls the whole selection back in the request transaction.
        await self.invoice_creation.quote_whole_amount(invoice, asset=asset)

    async def derive_deposit(self, invoice: Invoice, *, chain: EVMChainConfiguration) -> None:
        """The chosen chain's deposit clone for the invoice's unchanged salt and fixed destination; the watcher reads
        from the block it was predicted at."""
        if chain.key not in self.wiring.factory_clients:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED)
        predicted = await self.evm_deposit_targets.predict_deposit(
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
