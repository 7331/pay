"""The payer's "I paid" on an XMR invoice (PLAN.md section 14). Without a transaction id we look at the rows the scanner
already found, and with one the scanner checks that transaction. This never credits the invoice: the scanner writes the
row and the watcher credits it."""

from datetime import UTC, datetime
from http import HTTPStatus
import re

from fastapi import HTTPException

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import MoneroTransactionCheck, MoneroTransactionCheckOutcome
from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.enums import PaymentCheckOutcome
from app.payments.invoices.models import PaymentCheckResult
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import Invoice, MoneroPayment
from app.payments.monero_wallets.models import MoneroScannerReader
from app.shared.enums import RequestErrorCode

MONERO_TXID_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SIDECAR_OUTCOMES = {
    MoneroTransactionCheckOutcome.NOT_FOUND: PaymentCheckOutcome.TRANSACTION_UNKNOWN,
    MoneroTransactionCheckOutcome.FAILED: PaymentCheckOutcome.TRANSACTION_FAILED,
    MoneroTransactionCheckOutcome.OTHER_ADDRESS: PaymentCheckOutcome.OTHER_ADDRESS,
}


class MoneroPaymentChecks:
    """The payer's "I paid" on an XMR invoice."""

    def __init__(self, *, repository: InvoiceRepository, scanner_reader: MoneroScannerReader) -> None:
        self.repository = repository
        self.scanner_reader = scanner_reader
        self.monero_payment_rules = MoneroPaymentRules()

    async def check_invoice_payment(
        self,
        invoice: Invoice,
        *,
        chain: MoneroChainConfiguration,
        transaction_hash_text: str | None,
    ) -> PaymentCheckResult:
        asset_symbol = chain.assets[0].symbol
        invoice_rows = await self.repository.list_monero_payments([invoice.id])
        if transaction_hash_text is None:
            return self.check_invoice_rows_without_txid(invoice, invoice_rows=invoice_rows, asset_symbol=asset_symbol)
        txid = transaction_hash_text.strip().lower()
        if MONERO_TXID_PATTERN.fullmatch(txid) is None:
            return PaymentCheckResult(outcome=PaymentCheckOutcome.HASH_MALFORMED)
        transaction_check = await self.fetch_transaction_check(invoice, chain=chain, txid=txid)
        if transaction_check.outcome in SIDECAR_OUTCOMES:
            return PaymentCheckResult(outcome=SIDECAR_OUTCOMES[transaction_check.outcome])
        outcome = self.decide_transaction_outcome(invoice, chain=chain, txid=txid, invoice_rows=invoice_rows)
        return PaymentCheckResult(
            outcome=outcome, asset_symbol=asset_symbol, amount_base_units=transaction_check.amount_piconero
        )

    def check_invoice_rows_without_txid(
        self, invoice: Invoice, *, invoice_rows: list[MoneroPayment], asset_symbol: str
    ) -> PaymentCheckResult:
        """ "I paid" with no txid: credited but not counted yet, or on its way, is confirming; counted money is
        counted."""
        credited_amount = sum(row.amount_piconero for row in invoice_rows if self.monero_payment_rules.is_credited(row))
        now = datetime.now(UTC)
        pool_amount = sum(
            row.amount_piconero for row in invoice_rows if self.monero_payment_rules.is_on_its_way(row, now=now)
        )
        if credited_amount > invoice.received_base_units or pool_amount > 0:
            return PaymentCheckResult(
                outcome=PaymentCheckOutcome.PAYMENT_CONFIRMING,
                asset_symbol=asset_symbol,
                amount_base_units=max(credited_amount - invoice.received_base_units, 0) + pool_amount,
            )
        if invoice.received_base_units > 0:
            return PaymentCheckResult(
                outcome=PaymentCheckOutcome.PAYMENT_COUNTED,
                asset_symbol=asset_symbol,
                amount_base_units=invoice.received_base_units,
            )
        return PaymentCheckResult(outcome=PaymentCheckOutcome.NOTHING_FOUND)

    async def fetch_transaction_check(
        self, invoice: Invoice, *, chain: MoneroChainConfiguration, txid: str
    ) -> MoneroTransactionCheck:
        """The sidecar's check of one txid against the invoice wallet; a sidecar or node failure is unavailable."""
        match await self.scanner_reader.check_transaction(chain.key, txid=txid, invoice_id=invoice.id):
            case MoneroSidecarFailureKind():
                raise HTTPException(
                    status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE
                )
            case MoneroTransactionCheck() as transaction_check:
                pass
        if transaction_check.outcome == MoneroTransactionCheckOutcome.UNAVAILABLE:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE
            )
        return transaction_check

    def decide_transaction_outcome(
        self, invoice: Invoice, *, chain: MoneroChainConfiguration, txid: str, invoice_rows: list[MoneroPayment]
    ) -> PaymentCheckOutcome:
        """Counted when this invoice counted an output of the txid at final, after close when the closed invoice never
        saw it, else still confirming."""
        transaction_rows = [row for row in invoice_rows if row.txid == txid]
        if any(
            self.monero_payment_rules.is_counted_at_final(
                row,
                tip_height=invoice.latest_reading_block_number,
                confirmations_final=self.monero_payment_rules.get_invoice_confirmations_final(invoice, chain=chain),
            )
            for row in transaction_rows
        ):
            return PaymentCheckOutcome.PAYMENT_COUNTED
        if invoice.closed_at is not None and not transaction_rows:
            return PaymentCheckOutcome.PAYMENT_AFTER_CLOSE
        return PaymentCheckOutcome.PAYMENT_CONFIRMING
