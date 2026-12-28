from collections.abc import AsyncIterator
import csv
from datetime import UTC, datetime
from http import HTTPStatus
import io
import re

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, ChainConfiguration, MoneroChainConfiguration
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_rules import InvoiceRules
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import (
    DepositSweepEvent,
    Invoice,
    InvoicePayment,
    InvoiceStrayPayment,
    MoneroPayment,
)
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.price_quotes.models import QuoteValue
from app.payments.price_quotes.quote_facts_service import QuoteFactsService
from app.payments.price_quotes.service import PriceQuoteService
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.service import SettlementService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import RequestErrorCode
from app.shared.timestamps import UtcTimestampFormatter

EXPORT_BATCH_SIZE = 200

INVOICE_EXPORT_COLUMNS = [
    "row_kind",
    "occurred_at",
    "invoice_id",
    "invoice_created_at",
    "order_id",
    "invoice_status",
    "is_partial_payment_accepted",
    "has_late_payment",
    "note",
    "price_currency",
    "price_amount",
    "chain_id",
    "asset_symbol",
    "amount_due",
    "amount_received",
    "destination_address",
    "deposit_address",
    "paid_at",
    "payment_link_id",
    "row_status",
    "row_asset_symbol",
    "row_amount",
    "asset_price_usd",
    "transaction_hash",
    "block_number",
    "from_address",
    "to_address",
]

# A cell starting with one of these is a formula to Excel, LibreOffice and Google Sheets (OWASP CSV Injection),
# including the full-width forms some spreadsheets read as the ASCII ones.
FULL_WIDTH_FORMULA_SIGNS = "\uff1d\uff0b\uff0d\uff20"
FORMULA_LEADING_CHARACTERS = ("=", "+", "-", "@", "\t", "\r", "\n", *FULL_WIDTH_FORMULA_SIGNS)
FORMULA_AFTER_SEMICOLON_PATTERN = re.compile(rf";(\s*)(?=[=+\-@{FULL_WIDTH_FORMULA_SIGNS}])")


class InvoiceExportBatch:
    """One batch of invoices and everything their rows are built from, read on one session."""

    def __init__(
        self,
        *,
        invoices: list[Invoice],
        payments: list[InvoicePayment],
        stray_payments: list[InvoiceStrayPayment],
        monero_payments: list[MoneroPayment],
        sweep_events: list[DepositSweepEvent],
        operations: list[OperationValue],
        quotes_by_invoice: dict[str, list[QuoteValue]],
    ) -> None:
        self.invoices = invoices
        self.payments_by_invoice = self.group_by_invoice(payments)
        self.stray_payments_by_invoice = self.group_by_invoice(stray_payments)
        self.monero_payments_by_invoice = self.group_by_invoice(monero_payments)
        self.operations_by_invoice: dict[str, list[OperationValue]] = {}
        for operation in operations:
            self.operations_by_invoice.setdefault(operation.invoice_id, []).append(operation)
        self.sweep_events_by_deposit: dict[tuple[str, str], list[DepositSweepEvent]] = {}
        for event in sweep_events:
            self.sweep_events_by_deposit.setdefault((event.chain_key, event.deposit_address), []).append(event)
        self.quotes_by_invoice = quotes_by_invoice

    def group_by_invoice[RowWithInvoice: InvoicePayment | InvoiceStrayPayment | MoneroPayment](
        self,
        rows: list[RowWithInvoice],
    ) -> dict[str, list[RowWithInvoice]]:
        grouped: dict[str, list[RowWithInvoice]] = {}
        for row in rows:
            grouped.setdefault(row.invoice_id, []).append(row)
        return grouped


class InvoiceExportService:
    """An account's invoices and their money movements as CSV for accounting. Each payment, sweep
    and refund is a row that repeats its invoice's columns, so a sheet filtered to one kind still makes sense. Invoices
    are read in batches, each from one snapshot, so a large account never holds one long transaction."""

    def __init__(
        self, *, session_factory: async_sessionmaker[AsyncSession], redis: Redis, wiring: InvoiceWiring
    ) -> None:
        self.session_factory = session_factory
        self.redis = redis
        self.wiring = wiring
        self.chains_service = wiring.chains_service
        self.chain_facts_service = ChainFactsService()
        self.quote_facts_service = QuoteFactsService()
        self.operation_facts_service = OperationFactsService()
        self.invoice_rules = InvoiceRules()
        self.decimal_amount_formatter = DecimalAmountFormatter()
        self.utc_timestamp_formatter = UtcTimestampFormatter()

    def export_account_invoices(
        self,
        account_id: int,
        *,
        status: InvoiceStatus | None,
        created_from: datetime | None,
        created_before: datetime | None,
    ) -> tuple[str, AsyncIterator[str]]:
        """The file's name and its text, streamed; 400 ``time_range_invalid`` before the first byte."""
        if created_from is not None and created_before is not None and created_from >= created_before:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.TIME_RANGE_INVALID)
        return f"pay-7331-invoices-{datetime.now(UTC):%Y%m%d}.csv", self.stream_account_invoices_csv(
            account_id, status=status, created_from=created_from, created_before=created_before
        )

    async def stream_account_invoices_csv(
        self,
        account_id: int,
        *,
        status: InvoiceStatus | None,
        created_from: datetime | None,
        created_before: datetime | None,
    ) -> AsyncIterator[str]:
        """The header, then each batch's rows as CSV text (RFC 4180, CRLF line ends), oldest invoice first."""
        yield self.write_csv_rows([dict(zip(INVOICE_EXPORT_COLUMNS, INVOICE_EXPORT_COLUMNS, strict=True))])
        after: tuple[datetime, str] | None = None
        while True:
            async with self.session_factory() as session:
                # One snapshot per batch: rows of an invoice paid or swept mid-read still agree with each other.
                await session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
                )
                batch = await self.read_batch(
                    session,
                    account_id=account_id,
                    status=status,
                    created_from=created_from,
                    created_before=created_before,
                    after=after,
                )
            if not batch.invoices:
                return
            yield self.write_csv_rows(
                [row for invoice in batch.invoices for row in self.build_invoice_rows(invoice, batch=batch)]
            )
            if len(batch.invoices) < EXPORT_BATCH_SIZE:
                return
            last_invoice = batch.invoices[-1]
            after = (last_invoice.created_at, last_invoice.id)

    async def read_batch(
        self,
        session: AsyncSession,
        *,
        account_id: int,
        status: InvoiceStatus | None,
        created_from: datetime | None,
        created_before: datetime | None,
        after: tuple[datetime, str] | None,
    ) -> InvoiceExportBatch:
        repository = InvoiceRepository(session=session)
        invoices = await repository.list_account_invoices_for_export(
            account_id,
            status=status,
            created_from=created_from,
            created_before=created_before,
            after=after,
            limit=EXPORT_BATCH_SIZE,
        )
        invoice_ids = [invoice.id for invoice in invoices]
        deposit_addresses_by_chain: dict[str, list[str]] = {}
        for invoice in invoices:
            if invoice.deposit_address is not None:
                deposit_addresses_by_chain.setdefault(invoice.chain_key, []).append(invoice.deposit_address)
        sweep_events: list[DepositSweepEvent] = []
        for chain_key, deposit_addresses in deposit_addresses_by_chain.items():
            sweep_events.extend(await repository.list_sweep_events(chain_key, deposit_addresses=deposit_addresses))
        price_quote_service = PriceQuoteService(
            session,
            redis=self.redis,
            chains_service=self.chains_service,
            chainlink_clients=self.wiring.chainlink_clients,
        )
        settlement_service = SettlementService(session, operator_key_addresses=self.wiring.operator_key_addresses)
        return InvoiceExportBatch(
            invoices=invoices,
            payments=await repository.list_payments(invoice_ids),
            stray_payments=await repository.list_stray_payments(invoice_ids),
            monero_payments=await repository.list_monero_payments(invoice_ids),
            sweep_events=sweep_events,
            operations=await settlement_service.list_operations_for_invoices(invoice_ids),
            quotes_by_invoice=await price_quote_service.list_quotes_by_invoice(invoice_ids),
        )

    def write_csv_rows(self, rows: list[dict[str, str]]) -> str:
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=INVOICE_EXPORT_COLUMNS, restval="", lineterminator="\r\n")
        writer.writerows(rows)
        return buffer.getvalue()

    # An invoice's rows: its own, then one per payment, wrong-coin payment, sweep and refund, each repeating its columns

    def build_invoice_rows(self, invoice: Invoice, *, batch: InvoiceExportBatch) -> list[dict[str, str]]:
        chain = self.chains_service.chains_by_key.get(invoice.chain_key)
        asset = (
            self.chain_facts_service.find_asset(chain, symbol=invoice.asset_symbol)
            if chain is not None and invoice.asset_symbol
            else None
        )
        invoice_columns = self.build_invoice_columns(invoice, asset=asset)
        rows = [
            {
                **invoice_columns,
                "row_kind": "invoice",
                "occurred_at": self.format_time(invoice.created_at),
            }
        ]
        if chain is None:
            # A chain no longer enabled here: its amounts cannot be read without its decimals.
            return rows
        quotes = batch.quotes_by_invoice.get(invoice.id, [])
        if asset is not None:
            rows.extend(
                self.build_payment_row(invoice_columns, payment=payment, invoice=invoice, asset=asset, quotes=quotes)
                for payment in batch.payments_by_invoice.get(invoice.id, [])
            )
            rows.extend(
                self.build_monero_payment_rows(
                    invoice_columns,
                    monero_payments=batch.monero_payments_by_invoice.get(invoice.id, []),
                    invoice=invoice,
                    chain=chain,
                    asset=asset,
                )
            )
        rows.extend(
            self.build_stray_payment_row(invoice_columns, stray_payment=stray_payment, invoice=invoice, chain=chain)
            for stray_payment in batch.stray_payments_by_invoice.get(invoice.id, [])
        )
        sweep_events = (
            batch.sweep_events_by_deposit.get((invoice.chain_key, invoice.deposit_address), [])
            if invoice.deposit_address is not None
            else []
        )
        operations = batch.operations_by_invoice.get(invoice.id, [])
        rows.extend(
            self.build_sweep_rows(invoice_columns, sweep_events=sweep_events, operations=operations, chain=chain)
        )
        rows.extend(self.build_refund_rows(invoice_columns, operations=operations, chain=chain))
        return rows

    def build_invoice_columns(self, invoice: Invoice, *, asset: AssetConfiguration | None) -> dict[str, str]:
        return {
            "invoice_id": invoice.id,
            "invoice_created_at": self.format_time(invoice.created_at),
            "order_id": self.neutralize_formula_text(invoice.order_id),
            "invoice_status": invoice.status.value,
            "is_partial_payment_accepted": "true" if invoice.partial else "false",
            "has_late_payment": "true" if invoice.late_payment else "false",
            "note": self.neutralize_formula_text(invoice.note),
            "price_amount": self.build_price_amount_text(invoice, asset=asset),
            "price_currency": invoice.fiat_currency or (asset.symbol if asset is not None else ""),
            "chain_id": invoice.chain_key if invoice.asset_symbol is not None else "",
            "asset_symbol": asset.symbol if asset is not None else "",
            "amount_due": self.decimal_amount_formatter.format_base_units(
                invoice.amount_due_base_units, decimals=asset.decimals
            )
            if asset is not None and invoice.amount_due_base_units is not None
            else "",
            "amount_received": self.decimal_amount_formatter.format_base_units(
                invoice.received_base_units, decimals=asset.decimals
            )
            if asset is not None
            else "",
            "destination_address": invoice.destination_address,
            "deposit_address": invoice.deposit_address or "",
            "paid_at": self.format_time(invoice.paid_at),
            "payment_link_id": invoice.payment_link_id or "",
        }

    def build_price_amount_text(self, invoice: Invoice, *, asset: AssetConfiguration | None) -> str:
        """The fiat price, or the coin amount asked; blank for a coin of a chain no longer enabled here, whose decimals
        are unknown."""
        if invoice.fiat_amount is not None:
            return format(invoice.fiat_amount, "f")
        if asset is None or invoice.crypto_amount_base_units is None:
            return ""
        return self.decimal_amount_formatter.format_base_units(
            invoice.crypto_amount_base_units, decimals=asset.decimals
        )

    # Money that came in

    def build_payment_row(
        self,
        invoice_columns: dict[str, str],
        *,
        payment: InvoicePayment,
        invoice: Invoice,
        asset: AssetConfiguration,
        quotes: list[QuoteValue],
    ) -> dict[str, str]:
        quote = self.find_quote_live_at(quotes, block_timestamp=payment.block_timestamp)
        return {
            **invoice_columns,
            "row_kind": "payment",
            "occurred_at": self.format_block_time(payment.block_timestamp),
            "row_status": "final" if payment.final else "confirming",
            "row_asset_symbol": asset.symbol,
            "row_amount": self.decimal_amount_formatter.format_base_units(
                payment.amount_base_units, decimals=asset.decimals
            ),
            "asset_price_usd": self.decimal_amount_formatter.format_decimal_text(quote.asset_price_usd)
            if quote is not None
            else "",
            "transaction_hash": payment.transaction_hash or "",
            "block_number": str(payment.block_number),
            "from_address": payment.sender or "",
            "to_address": invoice.deposit_address or "",
        }

    def find_quote_live_at(self, quotes: list[QuoteValue], *, block_timestamp: int | None) -> QuoteValue | None:
        """The newest quote live at a payment's block time."""
        if block_timestamp is None:
            return None
        moment = datetime.fromtimestamp(block_timestamp, tz=UTC)
        live_quotes = [quote for quote in quotes if self.quote_facts_service.is_live_at(quote, moment=moment)]
        return live_quotes[-1] if live_quotes else None

    def build_monero_payment_rows(
        self,
        invoice_columns: dict[str, str],
        *,
        monero_payments: list[MoneroPayment],
        invoice: Invoice,
        chain: ChainConfiguration,
        asset: AssetConfiguration,
    ) -> list[dict[str, str]]:
        """Credited outputs only, as the Invoice resource lists them; a Monero sender is never known (ring signatures)."""
        match chain:
            case MoneroChainConfiguration():
                return [
                    {
                        **invoice_columns,
                        "row_kind": "payment",
                        "occurred_at": self.format_time(monero_payment.first_seen_at),
                        "row_status": "final"
                        if self.invoice_rules.is_counted_at_final(
                            monero_payment,
                            invoice=invoice,
                            chain=chain,
                        )
                        else "confirming",
                        "row_asset_symbol": asset.symbol,
                        "row_amount": self.decimal_amount_formatter.format_base_units(
                            monero_payment.amount_piconero, decimals=asset.decimals
                        ),
                        "transaction_hash": monero_payment.txid,
                        "block_number": str(monero_payment.block_height)
                        if monero_payment.block_height is not None
                        else "",
                        "to_address": invoice.deposit_address or "",
                    }
                    for monero_payment in monero_payments
                    if self.invoice_rules.is_credited(monero_payment)
                ]
            case _:
                return []

    def build_stray_payment_row(
        self,
        invoice_columns: dict[str, str],
        *,
        stray_payment: InvoiceStrayPayment,
        invoice: Invoice,
        chain: ChainConfiguration,
    ) -> dict[str, str]:
        stray_asset = self.chain_facts_service.find_asset(chain, symbol=stray_payment.asset_symbol)
        return {
            **invoice_columns,
            "row_kind": "stray_payment",
            "occurred_at": self.format_block_time(stray_payment.block_timestamp),
            "row_status": "final" if stray_payment.final else "confirming",
            "row_asset_symbol": stray_payment.asset_symbol,
            "row_amount": self.decimal_amount_formatter.format_base_units(
                stray_payment.amount_base_units, decimals=stray_asset.decimals
            )
            if stray_asset is not None
            else "",
            "transaction_hash": stray_payment.transaction_hash or "",
            "block_number": str(stray_payment.block_number),
            "from_address": stray_payment.sender or "",
            "to_address": invoice.deposit_address or "",
        }

    # Money that left: sweeps to the receiver and refunds to a payer

    def build_sweep_rows(
        self,
        invoice_columns: dict[str, str],
        *,
        sweep_events: list[DepositSweepEvent],
        operations: list[OperationValue],
        chain: ChainConfiguration,
    ) -> list[dict[str, str]]:
        """Every final sweep in every coin (the factory's ``DepositSwept``), then the gateway's sweeps under way or failed,
        which name no coin or amount (they move whatever the deposit holds), as the Invoice resource's ``sweeps``."""
        asset_by_token_address = {asset.token_address: asset for asset in chain.assets}
        rows: list[dict[str, str]] = []
        for event in sweep_events:
            if (sweep_asset := asset_by_token_address.get(event.token_address)) is None:
                continue
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "sweep",
                    "occurred_at": self.format_time(event.created_at),
                    "row_status": "final",
                    "row_asset_symbol": sweep_asset.symbol,
                    "row_amount": self.decimal_amount_formatter.format_base_units(
                        event.amount_base_units, decimals=sweep_asset.decimals
                    ),
                    "transaction_hash": event.transaction_hash,
                    "block_number": str(event.block_number),
                    "from_address": event.deposit_address,
                    "to_address": event.destination_address,
                }
            )
        for operation in operations:
            if operation.kind != OperationKind.SWEEP or self.operation_facts_service.is_sweep_for_another_key(
                operation
            ):
                continue
            if not (
                self.operation_facts_service.is_active(operation.status) or operation.status == OperationStatus.FAILED
            ):
                continue
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "sweep",
                    "occurred_at": self.format_time(operation.created_at),
                    "row_status": operation.status.value,
                    "transaction_hash": operation.transaction_hash or "",
                    "from_address": invoice_columns["deposit_address"],
                    "to_address": invoice_columns["destination_address"],
                }
            )
        return rows

    def build_refund_rows(
        self, invoice_columns: dict[str, str], *, operations: list[OperationValue], chain: ChainConfiguration
    ) -> list[dict[str, str]]:
        """Every refund attempt with its status, as the account view of the Invoice resource lists them."""
        rows: list[dict[str, str]] = []
        for operation in operations:
            if operation.kind != OperationKind.REFUND:
                continue
            refund_asset = (
                self.chain_facts_service.find_asset(chain, symbol=operation.asset_symbol)
                if operation.asset_symbol is not None
                else None
            )
            rows.append(
                {
                    **invoice_columns,
                    "row_kind": "refund",
                    "occurred_at": self.format_time(operation.created_at),
                    "row_status": operation.status.value,
                    "row_asset_symbol": refund_asset.symbol
                    if refund_asset is not None
                    else (operation.asset_symbol or ""),
                    "row_amount": self.decimal_amount_formatter.format_base_units(
                        operation.amount_base_units, decimals=refund_asset.decimals
                    )
                    if refund_asset is not None and operation.amount_base_units is not None
                    else "",
                    "transaction_hash": operation.transaction_hash or "",
                    # Paid from the operator's float, never from the deposit.
                    "to_address": operation.recipient_address or "",
                }
            )
        return rows

    # The text of a cell

    def format_time(self, moment: datetime | None) -> str:
        """An unknown time is an empty cell."""
        return self.utc_timestamp_formatter.format_utc_timestamp(moment) if moment is not None else ""

    def format_block_time(self, block_timestamp: int | None) -> str:
        return self.format_time(datetime.fromtimestamp(block_timestamp, tz=UTC)) if block_timestamp is not None else ""

    def neutralize_formula_text(self, text: str | None) -> str:
        """Keeps typed text (a note, an order id) from running as a spreadsheet formula by putting ``'`` in front of it.
        The characters are OWASP's (https://owasp.org/www-community/attacks/CSV_Injection), which warns that Excel may
        still run one after a save and reopen."""
        if not text:
            return ""
        # A sheet opened with ``;`` as its separator splits here; each piece must not start a formula either.
        text = FORMULA_AFTER_SEMICOLON_PATTERN.sub(r";\1'", text)
        starts_formula = text.startswith(FORMULA_LEADING_CHARACTERS) or text.lstrip().startswith(
            FORMULA_LEADING_CHARACTERS
        )
        return f"'{text}" if starts_formula else text
