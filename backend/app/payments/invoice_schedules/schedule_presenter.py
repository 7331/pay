from datetime import UTC, datetime

from app.payments.chains.accuracy_percent_formatter import AccuracyPercentFormatter
from app.payments.invoice_schedules.enums import InvoiceScheduleStatus
from app.payments.invoice_schedules.models import InvoiceScheduleResponse
from app.payments.invoice_schedules.schedule_facts_service import InvoiceScheduleFactsService
from app.payments.invoice_schedules.tables import InvoiceSchedule


class InvoiceSchedulePresenter:
    """A schedule as its account sees it."""

    def __init__(self) -> None:
        self.schedule_facts_service = InvoiceScheduleFactsService()

    def present_invoice_schedule(self, invoice_schedule: InvoiceSchedule) -> InvoiceScheduleResponse:
        status = InvoiceScheduleStatus(invoice_schedule.status)
        return InvoiceScheduleResponse(
            id=invoice_schedule.id,
            status=status,
            interval=self.schedule_facts_service.get_interval(invoice_schedule),
            starts_at=invoice_schedule.starts_at,
            ends_after_invoice_count=invoice_schedule.ends_after_invoice_count,
            ends_at=invoice_schedule.ends_at,
            next_period_start=self.schedule_facts_service.find_next_billed_period_start(
                invoice_schedule, now=datetime.now(UTC)
            )
            if status is InvoiceScheduleStatus.ACTIVE
            else None,
            created_invoice_count=invoice_schedule.created_invoice_count,
            last_invoice_created_at=invoice_schedule.last_invoice_created_at,
            last_failure_code=invoice_schedule.last_failure_code,
            last_failure_at=invoice_schedule.last_failure_at,
            amount=invoice_schedule.amount,
            currency=invoice_schedule.currency,
            chains=invoice_schedule.chain_keys,
            assets=invoice_schedule.assets,
            assets_by_chain=invoice_schedule.assets_by_chain,
            destination_address=invoice_schedule.destination_address,
            note=invoice_schedule.note,
            metadata=invoice_schedule.private_metadata,
            order_id_prefix=self.schedule_facts_service.get_order_id_prefix(invoice_schedule),
            lifetime_seconds=invoice_schedule.lifetime_seconds,
            accuracy_percent=(
                AccuracyPercentFormatter().format_percent(invoice_schedule.accuracy_percent)
                if invoice_schedule.accuracy_percent is not None
                else None
            ),
            return_url=invoice_schedule.return_url,
            success_url=invoice_schedule.success_url,
            callback_url=invoice_schedule.callback_url,
            paused_at=invoice_schedule.paused_at,
            ended_at=invoice_schedule.ended_at,
            created_at=invoice_schedule.created_at,
            updated_at=invoice_schedule.updated_at,
        )
