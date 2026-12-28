from collections.abc import AsyncIterator
import csv
from datetime import datetime
import io

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_export_batch import InvoiceExportBatch
from app.payments.invoices.invoice_export_row_builder import InvoiceExportRowBuilder
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import DepositSweepEvent
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.price_quotes.service import PriceQuoteService
from app.payments.settlements.service import SettlementService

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


class InvoiceExportService:
    """An account's invoices and their money movements as CSV for accounting (PLAN.md section 7.1). Each payment, sweep
    and refund is a row that repeats its invoice's columns, so a sheet filtered to one kind still makes sense. Invoices
    are read in batches, each from one snapshot, so a large account never holds one long transaction."""

    def __init__(
        self, *, session_factory: async_sessionmaker[AsyncSession], redis: Redis, wiring: InvoiceWiring
    ) -> None:
        self.session_factory = session_factory
        self.redis = redis
        self.wiring = wiring
        self.chains_service = wiring.chains_service
        self.row_builder = InvoiceExportRowBuilder(wiring.chains_service)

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
                [row for invoice in batch.invoices for row in self.row_builder.build_invoice_rows(invoice, batch=batch)]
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
