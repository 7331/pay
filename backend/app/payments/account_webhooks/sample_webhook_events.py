"""Sample invoice events for "Send test event" (2026-10-21): a made-up invoice of the account, shaped exactly like
``GET /api/v1/invoices/{id}`` (``InvoiceAccountResponse``), in the state each event type leaves an invoice in, so a
receiver can run its real handler against it.

Cryptomus' test webhook does the same for a status the merchant picks ("If these parameters are not provided, the
webhook will be sent with a test invoice", https://doc.cryptomus.com/merchant-api/payments/testing-webhook). Here a
sample is marked three ways so no receiver fulfils it: the body's top-level ``"is_test": true`` (absent from real events),
a ``webhook-id`` starting ``test_``, and ``"test": true`` in the invoice's ``metadata``. Its id is a fixed, well-formed
one the API has no invoice for (404), so a receiver that rereads it, as the docs ask, finds nothing to fulfil. It is
signed with the account's secret like every delivery. Addresses (EIP-55 checksummed) and hashes are fixed made-up
values (``0x7e57...`` is "test"), never a real deposit; the destination is the account's own payout address, as an
invoice it made would be.

Every deposit address event type (``deposit_address.*``, PLAN.md section 17) has one too: a made-up customer
address (``sda_TestSampLe7e57SampLe7e``, reading 404 as well) shaped like ``GET /api/v1/deposit-addresses/{deposit_address_id}``
without its payments, beside the payment or sweep the event is about, as the real event's ``data`` holds them.

Every ``InvoiceEventType`` an EVM invoice of an account can get has a sample, ``schedule.invoice_created`` (a schedule
made the invoice, PLAN.md section 18) included. Left out: the Monero-only ``seen`` and
``payment_held``, and the refund events (``invoice.refunded``, ``refund.*``): only invoices paying the operator's own
address get refunds, so an account's receiver never sees them.
"""

from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import JsonValue

from app.payments.account_webhooks.enums import WebhookTestEventType
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.models import AssetConfiguration, EvmChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoice_schedules.models import DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS
from app.payments.invoices.enums import (
    InvoiceEventType,
    InvoiceStatus,
    InvoiceSweepStatus,
    RefundUnavailableReason,
    StrayRefundHandling,
)
from app.payments.invoices.invoice_status_facts_service import InvoiceStatusFactsService
from app.payments.invoices.models import (
    EstimatedValue,
    InvoiceAccountResponse,
    InvoicePrice,
    InvoicePublicPayment,
    InvoicePublicStrayPayment,
    InvoiceQuote,
    InvoiceRefundOffer,
    InvoiceSweep,
)
from app.payments.invoices.payment_uris import PaymentUriBuilder
from app.payments.static_deposit_addresses.enums import StaticDepositAddressEventType
from app.payments.static_deposit_addresses.models import (
    DepositAddressPayment,
    DepositAddressResponse,
    DepositAddressSweep,
)
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import ApiErrorCode

SAMPLE_INVOICE_EVENT_TYPES = frozenset(InvoiceEventType).intersection(WebhookTestEventType)
SAMPLE_STATIC_DEPOSIT_ADDRESS_EVENT_TYPES = frozenset(StaticDepositAddressEventType).intersection(WebhookTestEventType)
SAMPLE_EVENT_TYPES = tuple(WebhookTestEventType)

# Well-formed like every invoice id (``inv_`` and 22 base58 characters), fixed so a test is recognisable.
SAMPLE_INVOICE_ID = "inv_TestSampLe7e57SampLe7e"
SAMPLE_DEPOSIT_ADDRESS = "0x7E577e577e577E577e577E577E577E577e577E57"
SAMPLE_PAYER_ADDRESS = "0xB0B0b0B0B0B0B0b0B0B0B0b0b0b0b0B0b0b0B0B0"
SAMPLE_PAYMENT_HASH = "0x" + "7e57" * 16
SAMPLE_SWEEP_HASH = "0x" + "5eef" * 16
SAMPLE_STRAY_HASH = "0x" + "57a7" * 16
SAMPLE_BLOCK_NUMBER = 78_000_000
SAMPLE_FIAT_AMOUNT = Decimal(5)
SAMPLE_EUR_PER_USD = Decimal("0.86")
SAMPLE_ORDER_ID = "test-order-1042"
SAMPLE_STATIC_DEPOSIT_ADDRESS_ID = "sda_TestSampLe7e57SampLe7e"
SAMPLE_CUSTOMER_REFERENCE = "test-customer-77"
SAMPLE_STATIC_DEPOSIT_PAYMENT_ID = "sdp_TestSampLe7e57SampLe7e"
SAMPLE_STRAY_STATIC_DEPOSIT_PAYMENT_ID = "sdp_TestSampLe7e57StrayPay"
# A scheduled invoice's sample (2026-10-21): its schedule id is as well-formed and as unknown as the invoice's, and its
# order id is the schedule's prefix and the period's day, as a real one's (payments/invoice_schedules).
SAMPLE_INVOICE_SCHEDULE_ID = "sch_TestSampLe7e57SampLe7e"
SAMPLE_SCHEDULED_ORDER_ID_PREFIX = "test-plan-77"


class SampleWebhookEventBuilder:
    """Builds the ``data`` of an account's test events."""

    def __init__(self, *, chains_service: ChainsService, public_base_url: str, destination_address: str) -> None:
        self.chains_service = chains_service
        self.public_base_url = public_base_url
        self.destination_address = destination_address
        self.chain_presenter = ChainPresenter()
        self.asset_facts_service = AssetFactsService()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def choose_sample_chain(self) -> EvmChainConfiguration:
        """The first EVM chain taking invoices, else the first EVM chain."""
        evm_chains = [
            chain for chain in self.chains_service.evm_chains if ChainFactsService().takes_invoices(chain)
        ] or self.chains_service.evm_chains
        if not evm_chains:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="event_type: no EVM chain is enabled here to make a sample on"
            )
        return evm_chains[0]

    def choose_sample_asset(self, chain: EvmChainConfiguration) -> AssetConfiguration:
        """A USD-pegged stablecoin when the chain has one, so the sample's amounts read as its 5 USD."""
        return next((asset for asset in chain.assets if asset.usd_peg), chain.assets[0])

    def build_sample_invoice(self, event_type: str, *, now: datetime) -> InvoiceAccountResponse:
        """The account view of the sample invoice as it stands right after ``event_type``."""
        if event_type not in SAMPLE_INVOICE_EVENT_TYPES:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"event_type: one of {', '.join(SAMPLE_EVENT_TYPES)}"
            )
        chain = self.choose_sample_chain()
        asset = self.choose_sample_asset(chain)
        native_asset = next(
            (coin for coin in chain.assets if self.asset_facts_service.is_native(coin)), chain.assets[0]
        )
        amount_due = SAMPLE_FIAT_AMOUNT
        received = {
            "invoice.payment_detected": Decimal(0),
            "invoice.underpaid": Decimal("2.5"),
            "invoice.overpaid": Decimal(6),
            "invoice.expired": Decimal(0),
            "invoice.cancelled": Decimal(0),
            "invoice.late_payment": Decimal(0),
            "invoice.stray_payment": Decimal(0),
            "schedule.invoice_created": Decimal(0),
        }.get(event_type, amount_due)
        status = {
            "invoice.payment_detected": InvoiceStatus.CONFIRMING,
            "invoice.underpaid": InvoiceStatus.UNDERPAID,
            "invoice.overpaid": InvoiceStatus.OVERPAID,
            "invoice.expired": InvoiceStatus.EXPIRED,
            "invoice.cancelled": InvoiceStatus.CANCELLED,
            "invoice.late_payment": InvoiceStatus.EXPIRED,
            "invoice.stray_payment": InvoiceStatus.AWAITING_PAYMENT,
            "schedule.invoice_created": InvoiceStatus.AWAITING_PAYMENT,
        }.get(event_type, InvoiceStatus.PAID)
        is_paid = InvoiceStatusFactsService().is_settled_by_payment(status)
        # As compute_remaining_base_units: 0 once paid, else the rest of the 5 USD (an expired or cancelled one's too).
        remaining = Decimal(0) if is_paid else max(amount_due - received, Decimal(0))
        created_at = now - timedelta(minutes=12)
        # The payment row the invoice lists: a seen, not yet final one while confirming; none when nothing was credited.
        # A late payment adds no row: the rescan finds money on the closed deposit's balance, flags the invoice and asks
        # for a sweep (ChainReadingsService.apply_rescan), so that sample shows the sweep under way.
        if event_type == "invoice.payment_detected":
            payment_is_final, payment_amount = False, amount_due
        else:
            payment_is_final, payment_amount = True, received
        payments = (
            [
                InvoicePublicPayment(
                    transaction_hash=SAMPLE_PAYMENT_HASH,
                    from_address=SAMPLE_PAYER_ADDRESS,
                    amount=self.decimal_amount_formatter.format_decimal_text(payment_amount),
                    block_number=SAMPLE_BLOCK_NUMBER,
                    is_final=payment_is_final,
                )
            ]
            if payment_amount > 0
            else []
        )
        sweeps = {
            "invoice.swept": [
                InvoiceSweep(
                    transaction_hash=SAMPLE_SWEEP_HASH,
                    asset_symbol=asset.symbol,
                    amount=self.decimal_amount_formatter.format_decimal_text(amount_due),
                    status=InvoiceSweepStatus.FINAL,
                )
            ],
            "invoice.sweep_failed": [
                InvoiceSweep(
                    transaction_hash=SAMPLE_SWEEP_HASH, asset_symbol=None, amount=None, status=InvoiceSweepStatus.FAILED
                )
            ],
            "invoice.late_payment": [
                InvoiceSweep(transaction_hash=None, asset_symbol=None, amount=None, status=InvoiceSweepStatus.PENDING)
            ],
        }.get(event_type, [])
        refund_offer_reason = (
            RefundUnavailableReason.RECEIVER_SETTLES if received != amount_due else RefundUnavailableReason.NOT_OVERPAID
        )
        stray_payments = (
            [
                InvoicePublicStrayPayment(
                    asset_symbol=native_asset.symbol,
                    amount="12.5",
                    from_address=SAMPLE_PAYER_ADDRESS,
                    transaction_hash=SAMPLE_STRAY_HASH,
                    block_number=SAMPLE_BLOCK_NUMBER,
                    is_final=True,
                    is_swept=False,
                    refund_handling=StrayRefundHandling.RECEIVER_SETTLES,
                )
            ]
            if event_type == "invoice.stray_payment"
            else []
        )
        note = "Test event: nothing was paid"
        is_scheduled = event_type == InvoiceEventType.SCHEDULED_INVOICE_CREATED
        # A scheduled invoice waits a schedule's default lifetime, the longest an invoice may.
        expires_at = created_at + (
            timedelta(seconds=DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS) if is_scheduled else timedelta(minutes=30)
        )
        sample_metadata: dict[str, JsonValue] = {"test": True, "plan": "premium"}
        # A scheduled invoice is made at its period's start.
        schedule_period_start = created_at.replace(microsecond=0) if is_scheduled else None
        order_id = f"{SAMPLE_SCHEDULED_ORDER_ID_PREFIX}-{created_at:%Y%m%d}" if is_scheduled else SAMPLE_ORDER_ID
        return InvoiceAccountResponse(
            id=SAMPLE_INVOICE_ID,
            url=f"{self.public_base_url}/i/{SAMPLE_INVOICE_ID}",
            status=status,
            is_partial_payment_accepted=False,
            has_late_payment=event_type == "invoice.late_payment",
            is_sweep_blocked=event_type == "invoice.sweep_failed",
            chain=self.chain_presenter.present_chain(chain),
            asset=self.chain_presenter.present_asset(asset),
            payment_options=[],
            deposit_address=SAMPLE_DEPOSIT_ADDRESS,
            amount_due=self.decimal_amount_formatter.format_decimal_text(amount_due),
            amount_received=self.decimal_amount_formatter.format_decimal_text(received),
            amount_remaining=self.decimal_amount_formatter.format_decimal_text(remaining),
            price=InvoicePrice(amount=f"{SAMPLE_FIAT_AMOUNT:.2f}", currency="USD"),
            estimated_value=EstimatedValue(
                usd=f"{SAMPLE_FIAT_AMOUNT:.2f}",
                eur=f"{SAMPLE_FIAT_AMOUNT * SAMPLE_EUR_PER_USD:.2f}",
            ),
            quote=InvoiceQuote(asset_price_usd="1", expires_at=expires_at),
            note=note,
            return_url=None,
            success_url=None,
            expires_at=expires_at,
            underpaid_open_until=None,
            payment_uri=PaymentUriBuilder().build_payment_uri(
                chain=chain,
                asset=asset,
                deposit_address=SAMPLE_DEPOSIT_ADDRESS,
                amount=int(remaining.scaleb(asset.decimals)),
                note=note,
            ),
            payments=payments,
            sweeps=sweeps,
            refunds=[],
            refund_offer=InvoiceRefundOffer(is_available=False, unavailable_reason=refund_offer_reason, senders=[]),
            stray_payments=stray_payments,
            is_payment_seen=False,
            confirmations=None,
            required_confirmations=None,
            seller_support_contact=None,
            created_at=created_at,
            updated_at=now,
            destination_address=self.destination_address,
            order_id=order_id,
            metadata=sample_metadata,
            underpayment_tolerance_percent="1",
            payment_link_id=None,
            schedule_id=SAMPLE_INVOICE_SCHEDULE_ID if is_scheduled else None,
            schedule_period_start=schedule_period_start,
            paid_at=now - timedelta(minutes=2) if is_paid else None,
            callback_url=None,
            replaces_invoice_id=None,
            replaced_by_invoice_id=None,
        )

    def build_sample_static_deposit_address_event_data(self, event_type: str, *, now: datetime) -> dict[str, JsonValue]:
        """The ``data`` of a deposit address event: the sample address as it stands after ``event_type`` (one
        5 USD payment counted; a stray coin is a second, uncounted row), and its ``payment`` or ``sweep``. The stray sample
        is native coin, which no Transfer log explains, so it has no sender or transaction hash."""
        chain = self.choose_sample_chain()
        asset = self.choose_sample_asset(chain)
        native_asset = next(
            (coin for coin in chain.assets if self.asset_facts_service.is_native(coin)), chain.assets[0]
        )
        is_stray = event_type == StaticDepositAddressEventType.STRAY_PAYMENT
        paid_at = now - timedelta(minutes=2)
        deposit_address_response = DepositAddressResponse(
            id=SAMPLE_STATIC_DEPOSIT_ADDRESS_ID,
            customer_reference=SAMPLE_CUSTOMER_REFERENCE,
            chain=self.chain_presenter.present_chain(chain),
            asset_symbols=[asset.symbol],
            address=SAMPLE_DEPOSIT_ADDRESS,
            destination_address=self.destination_address,
            is_sweep_blocked=event_type == StaticDepositAddressEventType.SWEEP_FAILED,
            total_received_usd=SAMPLE_FIAT_AMOUNT,
            payment_count=2 if is_stray else 1,
            last_payment_at=paid_at,
            created_at=now - timedelta(days=3),
            payments=[],
        )
        detail: dict[str, JsonValue]
        match event_type:
            case StaticDepositAddressEventType.PAYMENT_RECEIVED | StaticDepositAddressEventType.STRAY_PAYMENT:
                payment = DepositAddressPayment(
                    id=SAMPLE_STRAY_STATIC_DEPOSIT_PAYMENT_ID if is_stray else SAMPLE_STATIC_DEPOSIT_PAYMENT_ID,
                    asset_symbol=native_asset.symbol if is_stray else asset.symbol,
                    amount="12.5"
                    if is_stray
                    else self.decimal_amount_formatter.format_decimal_text(SAMPLE_FIAT_AMOUNT),
                    value_usd=None if is_stray else SAMPLE_FIAT_AMOUNT,
                    asset_price_usd=None if is_stray else Decimal(1),
                    is_credited=not is_stray,
                    uncredited_reason="wrong_coin" if is_stray else None,
                    transaction_hash=None if is_stray else SAMPLE_PAYMENT_HASH,
                    from_address=None if is_stray else SAMPLE_PAYER_ADDRESS,
                    block_number=SAMPLE_BLOCK_NUMBER,
                    created_at=paid_at,
                )
                detail = {"payment": payment.model_dump(mode="json")}
            case StaticDepositAddressEventType.SWEPT:
                detail = {
                    "sweep": DepositAddressSweep(transaction_hash=SAMPLE_SWEEP_HASH, status="final").model_dump(
                        mode="json"
                    )
                }
            case StaticDepositAddressEventType.SWEEP_FAILED:
                detail = {
                    "sweep": DepositAddressSweep(transaction_hash=SAMPLE_SWEEP_HASH, status="failed").model_dump(
                        mode="json"
                    )
                }
            case _:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.VALIDATION_ERROR, message=f"event_type: one of {', '.join(SAMPLE_EVENT_TYPES)}"
                )
        return {"deposit_address": deposit_address_response.model_dump(mode="json"), **detail}

    def build_sample_event_data(self, event_type: str, *, now: datetime) -> JsonValue:
        """The ``data`` of a test event: a message for ``webhook.test``, else the sample its event type is about."""
        if event_type == WebhookTestEventType.WEBHOOK_TEST:
            return {"message": "A test event from pay-7331."}
        if event_type in SAMPLE_STATIC_DEPOSIT_ADDRESS_EVENT_TYPES:
            return self.build_sample_static_deposit_address_event_data(event_type, now=now)
        return {"invoice": self.build_sample_invoice(event_type, now=now).model_dump(mode="json")}
