"""Applies the scanner's ``monero_payments`` rows to XMR invoices, locking the invoices in id order before their rows
(PLAN.md section 14). The money is already in the receiver's wallet, so there is no sweep and no refund. A block that
leaves the chain takes its credit back, and a failed cross-check holds the invoice at ``confirming``."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.chains.models import AssetConfiguration, MoneroChainConfiguration
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.invoices.enums import InvoiceEventType, InvoiceStatus
from app.payments.invoices.invoice_facts_service import InvoiceFactsService
from app.payments.invoices.invoice_status_facts_service import InvoiceStatusFactsService
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.tables import Invoice, MoneroPayment
from app.payments.invoices.wiring import InvoiceWiring

logger = structlog.get_logger(__name__)


class MoneroReadingsService:
    def __init__(self, session: AsyncSession, *, redis: Redis, wiring: InvoiceWiring) -> None:
        self.repository = InvoiceRepository(session=session)
        self.chain_readings_service = ChainReadingsService(session, redis=redis, wiring=wiring)
        self.invoice_service = self.chain_readings_service.invoice_service
        self.invoice_facts_service = InvoiceFactsService()
        self.monero_payment_rules = MoneroPaymentRules()

    async def apply_monero_payments(
        self, chain: MoneroChainConfiguration, *, confirmed_tip_height: int | None
    ) -> list[str]:
        """One pass over the open invoices of the chain that have payment rows: credits from the rows' cross-checks,
        final counting at the confirmed tip (``None``: nothing counts as final this tick, and the invoices keep the
        tip they last stored). Returns the ids of those held by a disagreeing check, for the operator alert."""
        open_invoice_ids = [invoice.id for invoice in await self.repository.list_unclosed_invoices(chain.key)]
        invoice_ids_with_rows = sorted(
            {
                monero_payment.invoice_id
                for monero_payment in await self.repository.list_monero_payments(open_invoice_ids)
            }
        )
        locked_invoices = await self.repository.lock_invoices(invoice_ids_with_rows)
        rows_by_invoice: dict[str, list[MoneroPayment]] = defaultdict(list)
        for monero_payment in await self.repository.list_monero_payments(invoice_ids_with_rows, lock=True):
            rows_by_invoice[monero_payment.invoice_id].append(monero_payment)
        asset = chain.assets[0]
        held_invoice_ids: list[str] = []
        for invoice in locked_invoices:
            if invoice.closed_at is not None or invoice.asset_symbol is None:
                continue
            invoice_rows = rows_by_invoice[invoice.id]
            if confirmed_tip_height is not None:
                invoice.latest_reading_block_number = confirmed_tip_height
            self.credit_and_uncredit_rows(invoice, invoice_rows=invoice_rows)
            held = any(self.monero_payment_rules.is_held(monero_payment) for monero_payment in invoice_rows)
            await self.apply_invoice_reading(
                invoice,
                chain=chain,
                asset=asset,
                invoice_rows=invoice_rows,
                confirmed_tip_height=confirmed_tip_height,
                held=held,
            )
            if held:
                held_invoice_ids.append(invoice.id)
        return held_invoice_ids

    def credit_and_uncredit_rows(self, invoice: Invoice, *, invoice_rows: list[MoneroPayment]) -> None:
        now = datetime.now(UTC)
        for monero_payment in invoice_rows:
            if monero_payment.credited_at is None and self.monero_payment_rules.is_creditable(monero_payment):
                monero_payment.credited_at = now
                logger.info(
                    "A Monero output in a block, agreed by a second node operator, was credited to its invoice",
                    invoice_id=invoice.id,
                    monero_payment_id=monero_payment.id,
                )
            elif monero_payment.credited_at is not None and not self.monero_payment_rules.is_creditable(monero_payment):
                monero_payment.credited_at = None
                logger.warning(
                    "A credited Monero output's block left the chain (a reorg); its credit was taken back",
                    invoice_id=invoice.id,
                    monero_payment_id=monero_payment.id,
                )

    async def apply_invoice_reading(
        self,
        invoice: Invoice,
        *,
        chain: MoneroChainConfiguration,
        asset: AssetConfiguration,
        invoice_rows: list[MoneroPayment],
        confirmed_tip_height: int | None,
        held: bool,
    ) -> None:
        """``ChainReadingsService.apply_deposit_reading``'s steps with credited outputs as `latest` and those counted
        at final (at the confirmed tip) as the finalized gross; nothing is swept, a settled invoice closes. A held
        invoice credits no rise at all (PLAN.md section 14: nothing credits until the operator settles it)."""
        credited_rows = [
            monero_payment for monero_payment in invoice_rows if self.monero_payment_rules.is_credited(monero_payment)
        ]
        final_rows = [
            monero_payment
            for monero_payment in credited_rows
            if self.monero_payment_rules.is_counted_at_final(
                monero_payment,
                tip_height=confirmed_tip_height,
                confirmations_final=self.monero_payment_rules.get_invoice_confirmations_final(invoice, chain=chain),
            )
        ]
        gross_latest = sum(monero_payment.amount_piconero for monero_payment in credited_rows)
        gross_final = sum(monero_payment.amount_piconero for monero_payment in final_rows)
        if gross_final > invoice.received_base_units and not held:
            await self.chain_readings_service.credit_rise(
                invoice,
                asset=asset,
                gross_received=gross_final,
                block_timestamp=self.find_rise_first_seen_timestamp(invoice, final_rows=final_rows),
            )
        if gross_latest > max(invoice.latest_gross_base_units, invoice.received_base_units):
            if invoice.status == InvoiceStatus.AWAITING_PAYMENT:
                invoice.status = InvoiceStatus.CONFIRMING
            await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.PAYMENT_DETECTED)
        elif invoice.status == InvoiceStatus.CONFIRMING and gross_latest <= invoice.received_base_units and not held:
            # What was credited left the chain (a reorg before final): nothing was received after all.
            invoice.status = InvoiceStatus.AWAITING_PAYMENT
        if held and invoice.status == InvoiceStatus.AWAITING_PAYMENT:
            invoice.status = InvoiceStatus.CONFIRMING
        invoice.latest_gross_base_units = max(gross_latest, invoice.received_base_units)
        if InvoiceStatusFactsService().is_settled_by_payment(invoice.status):
            # The payer paid the receiver's own wallet: nothing to sweep, so a settled invoice is done.
            invoice.closed_at = datetime.now(UTC)
        await self.record_seen_event(invoice, invoice_rows=invoice_rows)
        if held:
            await self.record_held_event(invoice)

    def find_rise_first_seen_timestamp(self, invoice: Invoice, *, final_rows: list[MoneroPayment]) -> int:
        """When the newest output of the rise was first seen (in the pool, usually), as Unix seconds: a payer who paid
        while the quote was live keeps it however long the confirmations take, as on EVM; outputs in chain order fill
        what was credited before."""
        running_total = 0
        rise_first_seen_times: list[datetime] = []
        for monero_payment in final_rows:
            running_total += monero_payment.amount_piconero
            if running_total > invoice.received_base_units:
                rise_first_seen_times.append(monero_payment.first_seen_at)
        return int(max(rise_first_seen_times).timestamp())

    async def record_seen_event(self, invoice: Invoice, *, invoice_rows: list[MoneroPayment]) -> None:
        """``invoice.seen`` while a pool transaction pays it, at most once per transaction the invoice has had."""
        if not any(self.monero_payment_rules.is_seen_in_pool(monero_payment) for monero_payment in invoice_rows):
            return
        transaction_count = len(
            {monero_payment.txid for monero_payment in invoice_rows if not monero_payment.double_spend_seen}
        )
        seen_event_count = (
            await self.invoice_service.account_event_service.count_invoice_events(
                [invoice.id], event_types=[InvoiceEventType.SEEN.value]
            )
        ).get((invoice.id, InvoiceEventType.SEEN.value), 0)
        if seen_event_count < transaction_count:
            await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.SEEN)

    async def record_held_event(self, invoice: Invoice) -> None:
        held_event_count = (
            await self.invoice_service.account_event_service.count_invoice_events(
                [invoice.id], event_types=[InvoiceEventType.PAYMENT_HELD.value]
            )
        ).get((invoice.id, InvoiceEventType.PAYMENT_HELD.value), 0)
        if held_event_count == 0:
            logger.warning(
                "A Monero output's check on a second node operator disagreed; the invoice is held at confirming",
                invoice_id=invoice.id,
            )
            await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.PAYMENT_HELD)

    # Late payments

    async def apply_late_monero_payments(self, chain: MoneroChainConfiguration) -> None:
        """Outputs that reached an invoice closed within ``recent_deposit_window_seconds`` (the sidecar keeps watching
        its wallet that long): each creditable one is credited as a row and the invoice marked late, with
        ``invoice.late_payment`` once per tick that finds new ones; a credited row of a closed invoice that is no
        longer creditable (its block left the chain) is uncredited. Nothing else changes: the money is already in the
        receiver's wallet, so there is nothing to sweep, the closed invoice's amounts stand, and ``late_payment``
        stays set once set, as on EVM."""
        closed_after = datetime.now(UTC) - timedelta(seconds=chain.recent_deposit_window_seconds)
        late_invoice_ids = await self.repository.list_recently_closed_invoice_ids_with_monero_payments_to_decide(
            chain.key, closed_after=closed_after
        )
        locked_invoices = await self.repository.lock_invoices(late_invoice_ids)
        rows_by_invoice: dict[str, list[MoneroPayment]] = defaultdict(list)
        for monero_payment in await self.repository.list_monero_payments(late_invoice_ids, lock=True):
            rows_by_invoice[monero_payment.invoice_id].append(monero_payment)
        now = datetime.now(UTC)
        for invoice in locked_invoices:
            if invoice.closed_at is None:
                continue
            for monero_payment in rows_by_invoice[invoice.id]:
                if monero_payment.credited_at is not None and not self.monero_payment_rules.is_creditable(
                    monero_payment
                ):
                    monero_payment.credited_at = None
                    logger.warning(
                        "A credited Monero output's block left the chain (a reorg); its credit was taken back",
                        invoice_id=invoice.id,
                        monero_payment_id=monero_payment.id,
                    )
            late_rows = [
                monero_payment
                for monero_payment in rows_by_invoice[invoice.id]
                if monero_payment.credited_at is None and self.monero_payment_rules.is_creditable(monero_payment)
            ]
            if not late_rows:
                continue
            for monero_payment in late_rows:
                monero_payment.credited_at = now
                logger.warning(
                    "A Monero output reached a closed invoice; it is marked late and the account told, nothing else changes",
                    invoice_id=invoice.id,
                    monero_payment_id=monero_payment.id,
                )
            invoice.late_payment = True
            await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.LATE_PAYMENT)

    # The clock

    async def expire_and_close_monero_invoices(
        self, chain: MoneroChainConfiguration, *, confirmed_tip_height: int | None
    ) -> None:
        """Expires unpaid invoices and closes underpaid ones past their deadline, with nothing to sweep. An invoice
        waits while an output of it is in the pool or just left it (``MoneroPaymentRules.has_just_left_pool``), in a
        block and not yet counted at final, or final and not credited for want of a price: its payer paid in time."""
        now = datetime.now(UTC)
        due_invoices = [
            invoice
            for invoice in await self.repository.list_unclosed_invoices(chain.key)
            if self.invoice_facts_service.is_unpaid_past_expiry(invoice, moment=now)
            or self.invoice_facts_service.is_underpaid_past_top_up_deadline(invoice, moment=now)
        ]
        due_invoice_ids = [invoice.id for invoice in due_invoices]
        locked_invoices = await self.repository.lock_invoices(due_invoice_ids)
        # Each invoice expires only when its own threshold says its outputs are not on their way.
        confirmations_final_by_invoice = {
            invoice.id: self.monero_payment_rules.get_invoice_confirmations_final(invoice, chain=chain)
            for invoice in locked_invoices
        }
        waiting_invoice_ids = {
            monero_payment.invoice_id
            for monero_payment in await self.repository.list_monero_payments(due_invoice_ids)
            if monero_payment.invoice_id in confirmations_final_by_invoice
            and self.monero_payment_rules.is_waiting_for_final(
                monero_payment,
                tip_height=confirmed_tip_height,
                confirmations_final=confirmations_final_by_invoice[monero_payment.invoice_id],
                now=now,
            )
        }
        for invoice in locked_invoices:
            if invoice.closed_at is not None or invoice.id in waiting_invoice_ids:
                continue
            if invoice.status == InvoiceStatus.UNDERPAID:
                if invoice.latest_gross_base_units <= invoice.received_base_units:
                    invoice.closed_at = now
                continue
            invoice.closed_at = now
            await self.invoice_service.change_status(
                invoice, status=InvoiceStatus.EXPIRED, event_type=InvoiceEventType.EXPIRED
            )
