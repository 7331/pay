from datetime import datetime

from app.payments.invoice_schedules.enums import InvoiceScheduleInterval, InvoiceScheduleStatus
from app.payments.invoice_schedules.periods import InvoiceSchedulePeriodCalendar
from app.payments.invoice_schedules.tables import InvoiceSchedule


class InvoiceScheduleFactsService:
    """Answers what a schedule's row implies: its interval, its periods' starts, its order id prefix, and whether it has
    ended or reached its end."""

    def __init__(self) -> None:
        self.period_calendar = InvoiceSchedulePeriodCalendar()

    def is_ended(self, status: InvoiceScheduleStatus) -> bool:
        return status in {InvoiceScheduleStatus.CANCELLED, InvoiceScheduleStatus.COMPLETED}

    def get_interval(self, invoice_schedule: InvoiceSchedule) -> InvoiceScheduleInterval:
        return InvoiceScheduleInterval(invoice_schedule.billing_interval)

    def compute_period_start(self, invoice_schedule: InvoiceSchedule, *, period_index: int) -> datetime:
        return self.period_calendar.compute_period_start(
            invoice_schedule.starts_at, interval=self.get_interval(invoice_schedule), period_index=period_index
        )

    def get_order_id_prefix(self, invoice_schedule: InvoiceSchedule) -> str:
        return invoice_schedule.order_id_prefix or invoice_schedule.id

    def has_reached_its_end(self, invoice_schedule: InvoiceSchedule, *, next_period_index: int) -> bool:
        """No more invoices: its count is made, or its next period would start at or after its end date."""
        if invoice_schedule.ends_after_invoice_count is not None:
            return invoice_schedule.created_invoice_count >= invoice_schedule.ends_after_invoice_count
        if invoice_schedule.ends_at is not None:
            return (
                self.compute_period_start(invoice_schedule, period_index=next_period_index) >= invoice_schedule.ends_at
            )
        return False

    def find_next_billed_period_start(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> datetime:
        """The start of the period the next invoice bills, as the runner picks it: the newest started period once it is
        at or past ``next_period_index`` (so a fresh schedule shows period 0, due now, and a skipped or failing period
        never shows), else ``next_period_index``'s start, still to come."""
        latest_started = self.period_calendar.find_latest_started_period_index(
            invoice_schedule.starts_at, interval=self.get_interval(invoice_schedule), now=now
        )
        next_billed_index = max(invoice_schedule.next_period_index, latest_started if latest_started is not None else 0)
        return self.compute_period_start(invoice_schedule, period_index=next_billed_index)
