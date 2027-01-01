"""An invoice schedule's interval and status."""

from enum import StrEnum


class ScheduleInterval(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    # On the start's day of the month, the month's last day when it has fewer (the 31st bills on 30 April).
    MONTHLY = "monthly"


class ScheduleStatus(StrEnum):
    # Makes an invoice as each period comes due.
    ACTIVE = "active"
    # Makes none; a period that starts while paused is never billed.
    PAUSED = "paused"
    # Ended by its account; invoices already made run their course.
    CANCELLED = "cancelled"
    # Ended by its own end: its invoice count or end date was reached.
    COMPLETED = "completed"


# constant: the account's cap, the order id prefix check and cancelling have to agree on which schedules have not ended
LIVE_SCHEDULE_STATUSES = frozenset({ScheduleStatus.ACTIVE, ScheduleStatus.PAUSED})


class InvoiceScheduleErrorCode(StrEnum):
    """Why a request about a schedule fails: the answer's ``detail``."""

    # The order id of the schedule's first invoice is another invoice's of the account.
    ORDER_ID_PREFIX_USED_BY_INVOICE = "order_id_prefix_used_by_invoice"
    # Another schedule of the account that has not ended makes order ids with this prefix: the two would make the same
    # order id on the same day, and a repeated order id answers the invoice already made.
    ORDER_ID_PREFIX_USED_BY_SCHEDULE = "order_id_prefix_used_by_schedule"
    # A period's order id (``<prefix>-<YYYYMMDD>``) is already another invoice's of the account: the schedule cannot
    # bill that period without answering that invoice instead. Recorded on the schedule, never answered to a request.
    ORDER_ID_TAKEN = "order_id_taken"
    SCHEDULE_CANCELLED = "schedule_cancelled"
    SCHEDULE_COMPLETED = "schedule_completed"
    SCHEDULE_NEEDS_EVM_CHAIN = "schedule_needs_evm_chain"
    SCHEDULE_NOT_FOUND = "schedule_not_found"
    # ``PAY_MAXIMUM_INVOICE_SCHEDULES_PER_ACCOUNT`` schedules that have not ended (active or paused).
    TOO_MANY_SCHEDULES = "too_many_schedules"
