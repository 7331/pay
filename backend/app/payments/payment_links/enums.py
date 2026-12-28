"""A quantity link's status as the pages show it."""

from enum import StrEnum


class PaymentLinkStatus(StrEnum):
    OPEN = "open"
    # No slot free right now, but some are held by open invoices that may end unpaid and free them.
    ALL_TAKEN = "all_taken"
    # Every slot is taken for good: paid, or by an invoice that closed underpaid or was paid too late.
    SOLD_OUT = "sold_out"
    # Closed by its account (or its account is gone).
    CLOSED = "closed"


class PaymentLinkErrorCode(StrEnum):
    """Why a request about a quantity link fails: the answer's ``detail``."""

    PAYMENT_LINK_CLOSED = "payment_link_closed"
    PAYMENT_LINK_NOT_FOUND = "payment_link_not_found"
    # Every slot is paid or held by an open invoice.
    SOLD_OUT = "sold_out"
