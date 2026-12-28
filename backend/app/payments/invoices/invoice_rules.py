"""Rules shared by invoice requests, payments, schedules and exports."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import math
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import JsonValue
from pydantic_core import to_json

from app.payments.chains.models import MoneroChainConfiguration
from app.payments.invoices.configuration import (
    MAXIMUM_METADATA_JSON_BYTES,
    MAXIMUM_METADATA_STRING_LENGTH,
    MAXIMUM_REQUEST_TIME_DISTANCE,
)
from app.payments.invoices.enums import UNPAID_STATUSES, InvoiceErrorCode, InvoiceStatus, MoneroCrossCheckState
from app.payments.invoices.models import InvoiceTemplateRequest, InvoiceTermsRequest
from app.payments.invoices.tables import (
    DepositSweepEvent,
    Invoice,
    InvoicePayment,
    InvoiceStrayPayment,
    MoneroPayment,
)
from app.payments.price_quotes.models import QuoteValue
from app.payments.price_quotes.quote_facts_service import QuoteFactsService

# Ten minutes: five mainnet blocks for the sidecar to scan the block a departed transaction landed in.
MONERO_POOL_DEPARTURE_GRACE_SECONDS = 600


class InvoiceRules:
    """Answers what an invoice offers, where it is paid, which of its deadlines passed and what a Monero payment counts
    for."""

    def invalid_request_field(self, message: str, *, field: str) -> RequestValidationError:
        return RequestValidationError([{"type": "value_error", "loc": ("body", field), "msg": message}])

    def check_invoice_terms(self, request: InvoiceTermsRequest) -> None:
        self.check_web_page_url(request.return_url, field="return_url")
        match request:
            case InvoiceTemplateRequest():
                self.check_web_page_url(request.success_url, field="success_url")
                if request.metadata is not None:
                    self.check_metadata(request.metadata)

    def check_web_page_url(self, url: str | None, *, field: str) -> None:
        """Only HTTP(S) links back to a shop. Preserve the URL exactly, including its query."""
        if url is None:
            return
        message = "must be an https:// or http:// URL with a host"
        try:
            parts = urlsplit(url)
        except ValueError:
            raise self.invalid_request_field(message, field=field) from None
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise self.invalid_request_field(message, field=field)

    def read_time(self, value: datetime) -> datetime:
        """A time without a zone is UTC, as everywhere in the API."""
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    def read_time_near_now(self, value: datetime, *, field: str) -> datetime:
        if abs((moment := self.read_time(value)) - datetime.now(UTC)) > MAXIMUM_REQUEST_TIME_DISTANCE:
            raise self.invalid_request_field("must be within 5 years of now", field=field)
        return moment

    def check_metadata(self, metadata: dict[str, JsonValue]) -> None:
        """Bounded as a whole, since every key and value travels in each webhook of the invoice."""
        self.check_metadata_value(metadata)
        if len(to_json(metadata)) > MAXIMUM_METADATA_JSON_BYTES:
            raise self.invalid_request_field(f"at most {MAXIMUM_METADATA_JSON_BYTES} bytes as JSON", field="metadata")

    def check_metadata_value(self, value: JsonValue) -> None:
        """Bounds every string, nested ones and keys too. PostgreSQL's jsonb holds neither NUL nor an infinite number
        (https://www.postgresql.org/docs/current/datatype-json.html)."""
        match value:
            case str() if len(value) > MAXIMUM_METADATA_STRING_LENGTH or "\x00" in value:
                raise self.invalid_request_field(
                    f"a string has at most {MAXIMUM_METADATA_STRING_LENGTH} characters and no NUL", field="metadata"
                )
            case dict():
                for nested_key, nested_value in value.items():
                    self.check_metadata_value(nested_key)
                    self.check_metadata_value(nested_value)
            case list():
                for item in value:
                    self.check_metadata_value(item)
            case float() if not math.isfinite(value):
                raise self.invalid_request_field("a number must be finite", field="metadata")
            case _:
                pass

    def is_unpaid_past_expiry(self, invoice: Invoice, *, moment: datetime) -> bool:
        return invoice.status in UNPAID_STATUSES and invoice.expires_at is not None and invoice.expires_at <= moment

    def is_underpaid_past_top_up_deadline(self, invoice: Invoice, *, moment: datetime) -> bool:
        return (
            invoice.status == InvoiceStatus.UNDERPAID
            and invoice.underpaid_open_until is not None
            and invoice.underpaid_open_until <= moment
        )

    def has_uncredited_money(self, invoice: Invoice, *, payments: Sequence[InvoicePayment]) -> bool:
        """An open invoice's money that is seen but not credited yet. Money no transaction explains (a contract sent it)
        counts too: it shows in the balance alone."""
        return invoice.closed_at is None and (
            invoice.latest_gross_base_units > invoice.received_base_units
            or any(not payment.final for payment in payments)
        )

    def find_live_quote(self, quotes: Sequence[QuoteValue], *, moment: datetime) -> QuoteValue | None:
        """The newest of an invoice's quotes, given oldest first, that was live at the moment."""
        return next((quote for quote in reversed(quotes) if QuoteFactsService().is_live_at(quote, moment=moment)), None)

    def get_offered_assets_by_chain(self, invoice: Invoice) -> dict[str, list[str]]:
        """The invoice's offered chains and coins; a row from before migration 0027 offers its own chain and coins."""
        return self.put_first_chain_first(
            invoice.offered_assets_by_chain or {invoice.chain_key: list(invoice.assets)},
            first_chain_key=invoice.chain_key,
        )

    def put_first_chain_first(
        self, offered_assets_by_chain: dict[str, list[str]], *, first_chain_key: str
    ) -> dict[str, list[str]]:
        """The maker's first chain ahead of the others: a jsonb column sorts its keys, so ``arbitrum`` offered before
        ``polygon`` would read back after it. The row's ``chain_key`` is that first chain until a payer picks one."""
        return dict(sorted(offered_assets_by_chain.items(), key=lambda offered: offered[0] != first_chain_key))

    def require_deposit_address(self, invoice: Invoice) -> str:
        """The deposit of an invoice whose coin is picked, which always has one (``ck_invoices_asset_symbol_requires_
        deposit_address``); 400 ``asset_not_picked`` for one still waiting for its pick."""
        if invoice.deposit_address is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.ASSET_NOT_PICKED)
        return invoice.deposit_address

    def sum_swept(self, sweep_events: Sequence[DepositSweepEvent]) -> dict[tuple[str, str | None], int]:
        """What the sweeps moved out per deposit and token address, None for the native coin."""
        swept: dict[tuple[str, str | None], int] = {}
        for event in sweep_events:
            key = (event.deposit_address, event.token_address)
            swept[key] = swept.get(key, 0) + event.amount_base_units
        return swept

    def sum_stray_by_symbol(self, stray_payments: Sequence[InvoiceStrayPayment]) -> dict[str, int]:
        """One invoice's money in each coin it did not ask for, final or not."""
        stray_by_symbol: dict[str, int] = {}
        for stray_payment in stray_payments:
            stray_by_symbol[stray_payment.asset_symbol] = (
                stray_by_symbol.get(stray_payment.asset_symbol, 0) + stray_payment.amount_base_units
            )
        return stray_by_symbol

    # Monero: only money in a block that a second operator confirmed is credited, never money in the pool. A payment that
    # just left the pool counts as on its way for ``MONERO_POOL_DEPARTURE_GRACE_SECONDS``, so no invoice expires in the
    # gap before its block is scanned.

    def is_in_block(self, monero_payment: MoneroPayment) -> bool:
        return monero_payment.block_height is not None and monero_payment.block_hash is not None

    def is_seen_in_pool(self, monero_payment: MoneroPayment) -> bool:
        return not self.is_in_block(monero_payment) and monero_payment.in_pool and not monero_payment.double_spend_seen

    def has_just_left_pool(self, monero_payment: MoneroPayment, *, now: datetime) -> bool:
        return (
            not self.is_in_block(monero_payment)
            and not monero_payment.in_pool
            and not monero_payment.double_spend_seen
            and monero_payment.updated_at > now - timedelta(seconds=MONERO_POOL_DEPARTURE_GRACE_SECONDS)
        )

    def is_on_its_way(self, monero_payment: MoneroPayment, *, now: datetime) -> bool:
        """Seen in the pool or just left it: unmined, never credited, and still expected in a block."""
        return self.is_seen_in_pool(monero_payment) or self.has_just_left_pool(monero_payment, now=now)

    def is_seen_by_payer(self, monero_payment: MoneroPayment, *, now: datetime) -> bool:
        """What the payer page shows as "Seen": in the pool or just left it, or in a block but not credited yet (its
        first check on a second operator still pending), so the page never falls back to the send screen while the
        money is on its way."""
        return self.is_on_its_way(monero_payment, now=now) or (
            self.is_in_block(monero_payment) and monero_payment.credited_at is None and not self.is_held(monero_payment)
        )

    def is_creditable(self, monero_payment: MoneroPayment) -> bool:
        return self.is_in_block(monero_payment) and monero_payment.cross_check_state == MoneroCrossCheckState.CONFIRMED

    def is_credited(self, monero_payment: MoneroPayment) -> bool:
        return monero_payment.credited_at is not None and self.is_in_block(monero_payment)

    def is_held(self, monero_payment: MoneroPayment) -> bool:
        """A check on a second operator disagreed with the row's node: the operator settles it, nothing credits."""
        return self.is_in_block(monero_payment) and MoneroCrossCheckState.MISMATCH in {
            monero_payment.cross_check_state,
            monero_payment.final_cross_check_state,
        }

    def count_confirmations(self, monero_payment: MoneroPayment, *, tip_height: int | None) -> int:
        """1 in the tip block itself; 0 out of a block or with no tip read yet."""
        if monero_payment.block_height is None or tip_height is None:
            return 0
        return max(tip_height - monero_payment.block_height + 1, 0)

    def get_invoice_confirmations_final(self, invoice: Invoice, *, chain: MoneroChainConfiguration) -> int:
        """The confirmations this invoice's outputs count final at: what the receiver chose when it was made,
        else the chain's ``chains.toml`` default (invoices of the previous release and open picks)."""
        return invoice.confirmations_final if invoice.confirmations_final is not None else chain.confirmations_final

    def is_counted_at_final(
        self, monero_payment: MoneroPayment, *, invoice: Invoice, chain: MoneroChainConfiguration
    ) -> bool:
        """At the confirmed tip the watcher last stored on the invoice, the one its credits were counted at."""
        return self.is_final_at_tip(
            monero_payment, invoice=invoice, chain=chain, tip_height=invoice.latest_reading_block_number
        )

    def is_final_at_tip(
        self,
        monero_payment: MoneroPayment,
        *,
        invoice: Invoice,
        chain: MoneroChainConfiguration,
        tip_height: int | None,
    ) -> bool:
        """``tip_height`` is None in a tick without a confirmed tip: nothing is final then."""
        return (
            self.is_credited(monero_payment)
            and self.count_confirmations(monero_payment, tip_height=tip_height)
            >= self.get_invoice_confirmations_final(invoice, chain=chain)
            and monero_payment.cross_check_state == MoneroCrossCheckState.CONFIRMED
            and monero_payment.final_cross_check_state == MoneroCrossCheckState.CONFIRMED
        )

    def is_waiting_for_final(
        self,
        monero_payment: MoneroPayment,
        *,
        invoice: Invoice,
        chain: MoneroChainConfiguration,
        tip_height: int | None,
        now: datetime,
    ) -> bool:
        return self.is_on_its_way(monero_payment, now=now) or (
            self.is_in_block(monero_payment)
            and not self.is_final_at_tip(monero_payment, invoice=invoice, chain=chain, tip_height=tip_height)
        )
