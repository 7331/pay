"""Static deposit address uncredited reasons and event types."""

from enum import StrEnum


class UncreditedReason(StrEnum):
    # A configured coin the address does not take: swept with the rest, never credited (the stray rule of a
    # receiver's invoice).
    WRONG_COIN = "wrong_coin"


class StaticDepositAddressEventType(StrEnum):
    """Each starts with ``deposit_address.``, which puts it in the webhook's scope and an API token's ``GET /events``
    (``WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE``)."""

    PAYMENT_RECEIVED = "deposit_address.payment_received"
    STRAY_PAYMENT = "deposit_address.stray_payment"
    SWEPT = "deposit_address.swept"
    SWEEP_FAILED = "deposit_address.sweep_failed"


class StaticDepositAddressErrorCode(StrEnum):
    """Why a request about a deposit address fails: the answer's ``detail``."""

    # The account holds ``PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT`` already.
    DEPOSIT_ADDRESS_LIMIT_REACHED = "deposit_address_limit_reached"
    DEPOSIT_ADDRESS_NOT_FOUND = "deposit_address_not_found"
