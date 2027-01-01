"""Made-up events for "Send test event", shaped exactly like real ones so you can run your real handler on them.
Each is marked as a test three ways (``is_test`` in the body, a ``webhook-id`` that starts with ``test_``,
``test`` in the metadata) and its id reads as 404, so nobody ships an order for it. Monero and refund events have no
sample, since an account's EVM invoice never gets them."""

from datetime import datetime, timedelta
from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException
from pydantic import JsonValue

from app.payments.account_webhooks.enums import WebhookTestEventType
from app.payments.chains.chain_facts_service import get_native_asset, takes_invoices
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration
from app.payments.chains.service import ChainsService, present_asset, present_chain
from app.payments.invoices.enums import (
    SETTLED_BY_PAYMENT_STATUSES,
    InvoiceEventType,
    InvoiceStatus,
    InvoiceSweepStatus,
    RefundUnavailableReason,
    StrayRefundHandling,
)
from app.payments.invoices.invoice_presenter import build_payment_uri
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
from app.payments.static_deposit_addresses.enums import StaticDepositAddressEventType, UncreditedReason
from app.payments.static_deposit_addresses.models import (
    DepositAddressPayment,
    DepositAddressResponse,
    DepositAddressSweep,
)
from app.shared.decimal_amount_formatter import format_decimal_text


class SampleWebhookEventBuilder:
    """Builds the ``data`` of an account's test events."""

    def __init__(
        self,
        *,
        chains_service: ChainsService,
        public_base_url: str,
        destination_address: str,
        deposit_address: str = "0x7E577e577e577E577e577E577E577E577e577E57",
        payer_address: str = "0xB0B0b0B0B0B0B0b0B0B0B0b0b0b0b0B0b0b0B0B0",
        payment_hash: str = "0x" + "7e57" * 16,
        sweep_hash: str = "0x" + "5eef" * 16,
        block_number: int = 78_000_000,
        fiat_amount: Decimal = Decimal(5),
    ) -> None:
        self.chains_service = chains_service
        self.public_base_url = public_base_url
        self.destination_address = destination_address
        self.deposit_address = deposit_address
        self.payer_address = payer_address
        self.payment_hash = payment_hash
        self.sweep_hash = sweep_hash
        self.block_number = block_number
        self.fiat_amount = fiat_amount

    def choose_sample_chain(self) -> EVMChainConfiguration:
        """The first EVM chain taking invoices, else the first EVM chain."""
        evm_chains = [
            chain for chain in self.chains_service.evm_chains if takes_invoices(chain)
        ] or self.chains_service.evm_chains
        if not evm_chains:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        return evm_chains[0]

    def choose_sample_asset(self, chain: EVMChainConfiguration) -> AssetConfiguration:
        """A USD-pegged stablecoin when the chain has one, so the sample's amounts read as its 5 USD."""
        return next((asset for asset in chain.assets if asset.usd_peg), chain.assets[0])

    def build_sample_invoice(
        self,
        event_type: WebhookTestEventType,
        *,
        now: datetime,
        # Well-formed like every invoice id (``inv_`` and 22 base58 characters), fixed so a test is recognisable.
        invoice_id: str = "inv_TestSampLe7e57SampLe7e",
    ) -> InvoiceAccountResponse:
        """The account view of the sample invoice as it stands right after ``event_type``."""
        chain = self.choose_sample_chain()
        asset = self.choose_sample_asset(chain)
        native_asset = get_native_asset(chain)
        amount_due = self.fiat_amount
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
        is_paid = status in SETTLED_BY_PAYMENT_STATUSES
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
                    transaction_hash=self.payment_hash,
                    from_address=self.payer_address,
                    amount=format_decimal_text(payment_amount),
                    block_number=self.block_number,
                    is_final=payment_is_final,
                )
            ]
            if payment_amount > 0
            else []
        )
        sweeps = {
            "invoice.swept": [
                InvoiceSweep(
                    transaction_hash=self.sweep_hash,
                    asset_symbol=asset.symbol,
                    amount=format_decimal_text(amount_due),
                    status=InvoiceSweepStatus.FINAL,
                )
            ],
            "invoice.sweep_failed": [
                InvoiceSweep(
                    transaction_hash=self.sweep_hash, asset_symbol=None, amount=None, status=InvoiceSweepStatus.FAILED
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
                    from_address=self.payer_address,
                    transaction_hash="0x" + "57a7" * 16,
                    block_number=self.block_number,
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
        expires_at = created_at + (timedelta(hours=12) if is_scheduled else timedelta(minutes=30))
        sample_metadata: dict[str, JsonValue] = {"test": True, "plan": "premium"}
        # A scheduled invoice is made at its period's start.
        schedule_period_start = created_at.replace(microsecond=0) if is_scheduled else None
        order_id = f"test-plan-77-{created_at:%Y%m%d}" if is_scheduled else "test-order-1042"
        return InvoiceAccountResponse(
            id=invoice_id,
            url=f"{self.public_base_url}/i/{invoice_id}",
            status=status,
            is_partial_payment_accepted=False,
            has_late_payment=event_type == "invoice.late_payment",
            is_sweep_blocked=event_type == "invoice.sweep_failed",
            is_network_off=False,
            chain=present_chain(chain),
            asset=present_asset(asset, public_base_url=self.public_base_url),
            payment_options=[],
            deposit_address=self.deposit_address,
            amount_due=format_decimal_text(amount_due),
            amount_received=format_decimal_text(received),
            amount_remaining=format_decimal_text(remaining),
            price=InvoicePrice(amount=f"{self.fiat_amount:.2f}", currency="USD"),
            estimated_value=EstimatedValue(
                usd=f"{self.fiat_amount:.2f}",
                eur=f"{self.fiat_amount * Decimal('0.86'):.2f}",
            ),
            quote=InvoiceQuote(asset_price_usd="1", expires_at=expires_at),
            note=note,
            return_url=None,
            success_url=None,
            expires_at=expires_at,
            underpaid_open_until=None,
            payment_uri=build_payment_uri(
                chain=chain,
                asset=asset,
                deposit_address=self.deposit_address,
                amount=int(remaining.scaleb(asset.decimals)),
                note=note,
            ),
            payments=payments,
            sweeps=sweeps,
            refunds=[],
            refund_offer=InvoiceRefundOffer(is_available=False, unavailable_reason=refund_offer_reason, senders=[]),
            stray_payments=stray_payments,
            is_payment_seen=event_type == InvoiceEventType.PAYMENT_DETECTED,
            confirmations=None,
            required_confirmations=None,
            seller_support_contact=None,
            created_at=created_at,
            updated_at=now,
            closed_at=now
            if event_type
            in {
                InvoiceEventType.EXPIRED,
                InvoiceEventType.CANCELLED,
                InvoiceEventType.SWEPT,
                InvoiceEventType.LATE_PAYMENT,
            }
            else None,
            destination_address=self.destination_address,
            order_id=order_id,
            metadata=sample_metadata,
            underpayment_tolerance_percent="1",
            payment_link_id=None,
            # A scheduled invoice's sample (2026-10-21): its schedule id is as well-formed and as unknown as the
            # invoice's, and its order id is the schedule's prefix and the period's day, as a real one's
            # (payments/invoice_schedules).
            schedule_id="sch_TestSampLe7e57SampLe7e" if is_scheduled else None,
            schedule_period_start=schedule_period_start,
            paid_at=now - timedelta(minutes=2) if is_paid else None,
            callback_url=None,
            replaces_invoice_id=None,
            replaced_by_invoice_id=None,
        )

    def build_sample_static_deposit_address_event_data(
        self, event_type: WebhookTestEventType, *, now: datetime
    ) -> dict[str, JsonValue]:
        """The ``data`` of a deposit address event: the sample address as it stands after ``event_type`` (one
        5 USD payment counted; a stray coin is a second, uncounted row), and its ``payment`` or ``sweep``. The stray sample
        is native coin, which no Transfer log explains, so it has no sender or transaction hash."""
        chain = self.choose_sample_chain()
        asset = self.choose_sample_asset(chain)
        native_asset = get_native_asset(chain)
        is_stray = event_type == StaticDepositAddressEventType.STRAY_PAYMENT
        paid_at = now - timedelta(minutes=2)
        deposit_address_response = DepositAddressResponse(
            id="sda_TestSampLe7e57SampLe7e",
            customer_reference="test-customer-77",
            chain=present_chain(chain),
            asset_symbols=[asset.symbol],
            address=self.deposit_address,
            destination_address=self.destination_address,
            is_sweep_blocked=event_type == StaticDepositAddressEventType.SWEEP_FAILED,
            total_received_usd=self.fiat_amount,
            payment_count=2 if is_stray else 1,
            last_payment_at=paid_at,
            created_at=now - timedelta(days=3),
            payments=[],
        )
        detail: dict[str, JsonValue]
        match event_type:
            case StaticDepositAddressEventType.PAYMENT_RECEIVED | StaticDepositAddressEventType.STRAY_PAYMENT:
                payment = DepositAddressPayment(
                    id="sdp_TestSampLe7e57StrayPay" if is_stray else "sdp_TestSampLe7e57SampLe7e",
                    asset_symbol=native_asset.symbol if is_stray else asset.symbol,
                    amount="12.5" if is_stray else format_decimal_text(self.fiat_amount),
                    value_usd=None if is_stray else self.fiat_amount,
                    asset_price_usd=None if is_stray else Decimal(1),
                    is_credited=not is_stray,
                    uncredited_reason=UncreditedReason.WRONG_COIN if is_stray else None,
                    transaction_hash=None if is_stray else self.payment_hash,
                    from_address=None if is_stray else self.payer_address,
                    block_number=self.block_number,
                    created_at=paid_at,
                )
                detail = {"payment": payment.model_dump(mode="json")}
            case StaticDepositAddressEventType.SWEPT:
                detail = {
                    "sweep": DepositAddressSweep(transaction_hash=self.sweep_hash, status="final").model_dump(
                        mode="json"
                    )
                }
            # A failed sweep, the only other deposit address event.
            case _:
                detail = {
                    "sweep": DepositAddressSweep(transaction_hash=self.sweep_hash, status="failed").model_dump(
                        mode="json"
                    )
                }
        return {"deposit_address": deposit_address_response.model_dump(mode="json"), **detail}

    def build_sample_event_data(self, event_type: WebhookTestEventType, *, now: datetime) -> JsonValue:
        """The ``data`` of a test event: a message for ``webhook.test``, else the sample its event type is about."""
        if event_type == WebhookTestEventType.WEBHOOK_TEST:
            return {"message": "A test event from Pay."}
        if event_type in StaticDepositAddressEventType:
            return self.build_sample_static_deposit_address_event_data(event_type, now=now)
        return {"invoice": self.build_sample_invoice(event_type, now=now).model_dump(mode="json")}
