"""Static deposit address uncredited reasons and event types (PLAN.md section 17)."""

from enum import StrEnum

from app.payments.account_events.webhook_event_scope import DEPOSIT_ADDRESS_EVENT_PREFIX


class UncreditedReason(StrEnum):
    # A configured coin the address does not take: swept with the rest, never credited (the stray rule of a
    # receiver's invoice).
    WRONG_COIN = "wrong_coin"


class StaticDepositAddressEventType(StrEnum):
    """Each starts with ``DEPOSIT_ADDRESS_EVENT_PREFIX``, which puts it in the webhook's scope (and an API
    token's ``GET /events``)."""

    PAYMENT_RECEIVED = f"{DEPOSIT_ADDRESS_EVENT_PREFIX}payment_received"
    STRAY_PAYMENT = f"{DEPOSIT_ADDRESS_EVENT_PREFIX}stray_payment"
    SWEPT = f"{DEPOSIT_ADDRESS_EVENT_PREFIX}swept"
    SWEEP_FAILED = f"{DEPOSIT_ADDRESS_EVENT_PREFIX}sweep_failed"


class StaticDepositAddressErrorCode(StrEnum):
    """Why a request about a deposit address fails: the answer's ``detail``."""

    # The account holds ``PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT`` already.
    DEPOSIT_ADDRESS_LIMIT_REACHED = "deposit_address_limit_reached"
    DEPOSIT_ADDRESS_NOT_FOUND = "deposit_address_not_found"
