"""What the static deposit address services take and return, the watcher's scan included (PLAN.md section 17).

Deposit address request bodies and resources (PLAN.md section 17). Amounts are decimal strings.

Typed log records of the static_deposit_addresses domain. Ids, chains and counts; a creation also names the deposit
and its destination (the recovery path, as ``invoice_create``), never the salt, the seed or the customer reference.
"""

from datetime import datetime
from decimal import Decimal
import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.payments.chains.models import InvoiceChain
from app.payments.invoices.models import MAXIMUM_INVOICE_ASSETS, AssetSymbol
from app.shared.logging import LogEvent
from app.shared.models import ApiRequest, ApiResponse


class StaticDepositAddressTotals(BaseModel):
    model_config = ConfigDict(frozen=True)

    received_usd: Decimal
    payment_count: int
    last_payment_at: datetime | None


class ScannedStaticDeposit(BaseModel):
    """One address as the watcher's scan pages it."""

    model_config = ConfigDict(frozen=True)

    static_deposit_address_id: str
    deposit_address: str
    created_at: datetime
    last_scanned_block_number: int | None
    # The tokens its sweeps leave out: money in them is not a sweep that never got asked.
    skipped_sweep_token_symbols: tuple[str, ...] = ()


class StaticDepositReading(BaseModel):
    """One address's balance in every configured coin at the finalized block (a failed read is absent, so that coin
    is left for the next pass)."""

    model_config = ConfigDict(frozen=True)

    static_deposit_address_id: str
    balances_by_symbol: dict[str, int]


class StaticDepositRise(BaseModel):
    """New money in one coin of one address: its gross over what its payment rows explain."""

    model_config = ConfigDict(frozen=True)

    static_deposit_address_id: str
    deposit_address: str
    asset_symbol: str
    token_address: str | None
    amount_base_units: int
    # Where the Transfer logs explaining it start: after the last scanned block.
    last_scanned_block_number: int | None


class StaticDepositRiseSearch(BaseModel):
    """A slice's new money, and the (address id, coin) pairs whose gross fell below what their rows hold (nothing
    recorded for those; the scan logs a pair when it enters that state, not every pass)."""

    model_config = ConfigDict(frozen=True)

    rises: list[StaticDepositRise]
    gross_below_recorded_keys: frozenset[tuple[str, str]]


class StaticDepositTransfer(BaseModel):
    """One Transfer log into a static address, read at or below the finalized block."""

    model_config = ConfigDict(frozen=True)

    deposit_address: str
    token_address: str
    transaction_hash: str
    log_index: int
    sender: str
    amount_base_units: int
    block_number: int


# The merchant's own customer id: letters, digits and ``_ . : @ + -``, as an order id or an email address reads.
CUSTOMER_REFERENCE_PATTERN = r"^[A-Za-z0-9_.:@+\-]{1,128}$"
CUSTOMER_REFERENCE_MAXIMUM_LENGTH = 128


class CreateDepositAddressRequest(ApiRequest):
    customer_reference: str = Field(pattern=CUSTOMER_REFERENCE_PATTERN, max_length=CUSTOMER_REFERENCE_MAXIMUM_LENGTH)
    # An EVM network; left out, the first one ``GET /chains`` lists.
    chain_id: str | None = Field(default=None, max_length=32)
    # The coins it credits; left out, the account's saved coins on that network.
    asset_symbols: list[AssetSymbol] | None = Field(default=None, min_length=1, max_length=MAXIMUM_INVOICE_ASSETS)
    # The payout address may be a contract (a Safe) only when this is set, as for an invoice (PLAN.md section 3).
    allow_contract_destination: bool = False


class DepositAddressPayment(ApiResponse):
    # `sdp_` and 22 random characters.
    id: str
    asset_symbol: str
    amount: str
    # What it was worth when it was credited. Null when uncredited money found no price; a credited payment always has
    # one.
    value_usd: Decimal | None
    asset_price_usd: Decimal | None
    # False for a coin the address does not take: swept to the receiver with the rest, never counted.
    is_credited: bool
    uncredited_reason: Literal["wrong_coin"] | None
    # Both null when no transaction explains the money (a contract sent it).
    transaction_hash: str | None
    from_address: str | None
    block_number: int
    created_at: datetime


class DepositAddressResponse(ApiResponse):
    id: str
    customer_reference: str
    chain: InvoiceChain
    # The coins it credits.
    asset_symbols: list[str]
    # Where the customer pays, as often as they like.
    address: str
    # Where the money is swept to: the account's payout address when it was made.
    destination_address: str
    # A sweep failed and the operator looks into it before another is tried.
    is_sweep_blocked: bool
    # The credited payments' USD sum.
    total_received_usd: Decimal
    payment_count: int
    last_payment_at: datetime | None
    created_at: datetime
    # The newest 100, only on ``GET /deposit-addresses/{deposit_address_id}``; ``[]`` elsewhere.
    payments: list[DepositAddressPayment]


class DepositAddressPageResponse(ApiResponse):
    items: list[DepositAddressResponse]
    # Fetches the page after this one; null once there is none.
    next_cursor: str | None


class DepositAddressSweep(ApiResponse):
    transaction_hash: str | None
    status: str


class StaticDepositAddressCreated(LogEvent):
    message = "Static deposit address created"
    operation = "static_deposit_address_create"
    static_deposit_address_id: str
    account_id: int
    chain_key: str
    deposit_address: str
    destination_address: str


class StaticDepositPaymentRecorded(LogEvent):
    message = "Money on a static deposit address recorded"
    operation = "static_deposit_scan"
    static_deposit_address_id: str
    asset_symbol: str
    credited: bool
    uncredited_reason: str | None
    attributed: bool


class StaticDepositCreditDeferred(LogEvent):
    message = "Static deposit address left for the next pass: no price for a coin it received"
    operation = "static_deposit_scan"
    level = logging.WARNING
    static_deposit_address_id: str
    asset_symbol: str


class StaticDepositGrossWentDown(LogEvent):
    message = "A static deposit address holds less than its payments explain; nothing recorded"
    operation = "static_deposit_scan"
    level = logging.WARNING
    static_deposit_address_id: str
    asset_symbol: str


class StaticDepositSweepOutcomeApplied(LogEvent):
    message = "Static deposit sweep outcome applied"
    operation = "static_deposit_sweep"
    static_deposit_address_id: str
    operation_id: int
    status: str


class StaticDepositSweepRequestedByHand(LogEvent):
    message = "Static deposit address sweep requested by the operator"
    operation = "static_deposit_sweep"
    static_deposit_address_id: str
    recorded: bool
