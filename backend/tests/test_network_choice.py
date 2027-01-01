"""An account turns networks on and off for what it makes next, and an invoice of a network the operator switched off
still reads as it was, without asking anyone to pay."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.payments.accounts.models import AccountAccess, UpdateAccountRequest
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.chains.enabled_chains import read_enabled_chains, read_switched_off_chains
from app.payments.chains.enums import ChainErrorCode, ChainStatus
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.service import ChainsService
from app.payments.invoices.configuration import read_invoice_settings
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_export_service import InvoiceExportService
from app.payments.invoices.invoice_presenter import present_public_invoice
from app.payments.invoices.models import InvoicePublicResponse
from app.payments.invoices.offered_chains import InvoiceOffers
from app.payments.invoices.service import InvoiceService
from app.payments.invoices.tables import Invoice, InvoicePayment, MoneroPayment


def read_chains(enabled_chains: str, **overrides: str) -> ChainsService:
    with patch.dict("os.environ", {"PAY_ENABLED_CHAINS": enabled_chains, **overrides}, clear=True):
        return ChainsService(chains=read_enabled_chains(), switched_off_chains=read_switched_off_chains())


def build_wiring(chains_service: ChainsService) -> Mock:
    with patch.dict("os.environ", {"PAY_INVOICE_SALT_SEED": "ab" * 32}, clear=True):
        invoice_settings = read_invoice_settings()
    return Mock(
        chains_service=chains_service,
        factory_clients={chain.key: Mock() for chain in chains_service.evm_chains},
        chainlink_clients={},
        invoice_settings=invoice_settings,
        public_base_url="https://pay.example",
    )


class SwitchedOffChainsTests(TestCase):
    def test_every_other_chain_can_still_be_shown(self) -> None:
        # A chain that is off keeps its old overrides, however wrong they are by now.
        chains_service = read_chains(
            "polygon", PAY_RPC_URLS_ARBITRUM="https://only.one", PAY_MONERO_NODES_MONERO="nonsense"
        )
        self.assertEqual(list(chains_service.chains_by_key), ["polygon"])
        for chain_key in ("polygon", "arbitrum", "monero"):
            with self.subTest(chain_key=chain_key):
                chain = chains_service.find_chain_to_show(chain_key)
                self.assertEqual(chain.key if chain else None, chain_key)
        self.assertIsNone(chains_service.find_chain_to_show("gone"))
        with self.assertRaises(HTTPException) as raised:
            chains_service.get_chain("arbitrum")
        self.assertEqual(raised.exception.detail, ChainErrorCode.CHAIN_NOT_ENABLED)


class ChainStatusTests(IsolatedAsyncioTestCase):
    async def test_a_silent_chain_is_delayed_and_an_unread_one_unknown(self) -> None:
        for last_tick, expected_status in (
            (2.0, ChainStatus.WORKING),
            (600.0, ChainStatus.DELAYED),
            (None, ChainStatus.DELAYED),
            (RedisError(), None),
        ):
            with (
                self.subTest(last_tick=last_tick),
                patch.object(
                    WatcherHeartbeatService, "find_seconds_since_last_tick", AsyncMock(side_effect=[last_tick])
                ),
            ):
                chain_list = await read_chains("monero").present_chain_list_response(
                    heartbeat_service=WatcherHeartbeatService(AsyncMock()), public_base_url="https://pay.example.com"
                )
                self.assertEqual([chain.status for chain in chain_list.items], [expected_status])


class AccountNetworksTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.chains_service = read_chains("polygon,arbitrum")
        self.preferences_service = AccountPreferencesService(AsyncMock(), chains_service=self.chains_service)
        self.account_access = AccountAccess(
            account_id=1,
            username="shop",
            payout_address="0x" + "22" * 20,
            account_session_id=1,
            account_passkey_id=1,
            accepted_asset_symbols_by_chain={"polygon": ["USDC"], "arbitrum": ["ETH", "USDC"]},
            confirmations_final_by_chain={},
            invoice_lifetime_seconds_by_chain={},
            accuracy_percent_by_chain={},
            support_contact=None,
        )

    async def test_only_an_empty_saved_list_turns_a_network_off(self) -> None:
        for saved, expected in (
            ({}, ["ETH", "USDC", "USDT"]),
            ({"arbitrum": []}, []),
            ({"arbitrum": ["usdc"]}, ["USDC"]),
            ({"arbitrum": ["DELISTED"]}, ["ETH", "USDC", "USDT"]),
        ):
            with self.subTest(saved=saved):
                resolved = await self.preferences_service.resolve_accepted_asset_symbols_by_chain(
                    1, saved_by_chain=saved
                )
                self.assertCountEqual(resolved["arbitrum"], expected)

    async def test_an_empty_list_is_saved_and_a_field_left_out_is_not(self) -> None:
        with patch.object(self.preferences_service.repository, "merge_accepted_asset_symbols", AsyncMock()) as merge:
            left_out = UpdateAccountRequest.model_validate({"chain_settings": {"polygon": {}}})
            await self.preferences_service.save_account_settings(self.account_access, update_request=left_out)
            merge.assert_not_awaited()
            turned_off = UpdateAccountRequest.model_validate({"chain_settings": {"polygon": {"accepted_assets": []}}})
            session = await self.preferences_service.save_account_settings(
                self.account_access, update_request=turned_off
            )
            merge.assert_awaited_once_with(1, accepted_asset_symbols_by_chain={"polygon": []})
        self.assertEqual(session.chain_settings["polygon"].accepted_assets, [])
        self.assertEqual(session.chain_settings["arbitrum"].accepted_assets, ["ETH", "USDC"])
        with self.assertRaises(ValidationError):
            UpdateAccountRequest.model_validate({"chain_settings": {"polygon": {"accepted_assets": None}}})

    def test_new_offers_leave_a_turned_off_network_out(self) -> None:
        invoice_offers = InvoiceOffers(build_wiring(self.chains_service))
        polygon_off = {"polygon": [], "arbitrum": ["USDC"]}
        for currency in ("USD", "USDC"):
            offer = invoice_offers.resolve_account_invoice_offer(
                None, currency=currency, accepted_asset_symbols_by_chain=polygon_off
            )
            self.assertEqual(offer.chain_keys, ["arbitrum"])
        public_offer = invoice_offers.resolve_public_invoice_offer(None, accepted_asset_symbols_by_chain=polygon_off)
        self.assertEqual(public_offer.chain_keys, ["arbitrum"])
        signed_out_offer = invoice_offers.resolve_public_invoice_offer(None, accepted_asset_symbols_by_chain={})
        self.assertEqual(signed_out_offer.chain_keys, ["polygon", "arbitrum"])

    def test_naming_a_turned_off_network_is_an_error(self) -> None:
        invoice_offers = InvoiceOffers(build_wiring(self.chains_service))
        polygon_off = {"polygon": [], "arbitrum": ["USDC"]}
        everything_off: dict[str, list[str]] = {"polygon": [], "arbitrum": []}
        requests: tuple[tuple[dict[str, list[str] | None] | None, dict[str, list[str]]], ...] = (
            ({"polygon": ["USDC"]}, polygon_off),
            ({"arbitrum": ["USDC"], "polygon": None}, polygon_off),
            (None, everything_off),
        )
        for accepted_assets, saved in requests:
            with self.subTest(accepted_assets=accepted_assets), self.assertRaises(HTTPException) as raised:
                invoice_offers.resolve_account_invoice_offer(
                    accepted_assets, currency="USD", accepted_asset_symbols_by_chain=saved
                )
            self.assertEqual(raised.exception.detail, ChainErrorCode.CHAIN_TURNED_OFF)


class SwitchedOffInvoiceTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.deposit_address = "0x" + "11" * 20
        self.receiver_address = "0x" + "22" * 20
        self.now = datetime(2026, 12, 31, tzinfo=UTC)

    def build_invoice(
        self, status: InvoiceStatus, *, chain_key: str = "polygon", asset_symbol: str = "USDC"
    ) -> Invoice:
        is_picked = status != InvoiceStatus.AWAITING_ASSET
        return Invoice(
            id="inv_1",
            chain_key=chain_key,
            status=status,
            partial=False,
            late_payment=False,
            sweep_blocked=False,
            assets=[asset_symbol],
            offered_assets_by_chain={chain_key: [asset_symbol]},
            asset_symbol=asset_symbol if is_picked else None,
            deposit_address=self.deposit_address if is_picked else None,
            destination_address=self.receiver_address,
            crypto_amount_base_units=5_000_000,
            amount_due_base_units=5_000_000,
            received_base_units=5_000_000 if status == InvoiceStatus.PAID else 0,
            excess_base_units=0,
            latest_gross_base_units=0,
            latest_reading_block_number=20,
            note="",
            accuracy_percent=Decimal("1.0"),
            created_at=self.now,
            updated_at=self.now,
            closed_at=self.now if status == InvoiceStatus.PAID else None,
        )

    async def present(
        self,
        invoice: Invoice,
        *,
        enabled_chains: str,
        payments: list[InvoicePayment] | None = None,
        monero_payments: list[MoneroPayment] | None = None,
    ) -> InvoicePublicResponse:
        invoice_service = InvoiceService(
            AsyncMock(), redis=AsyncMock(), wiring=build_wiring(read_chains(enabled_chains))
        )
        with (
            patch.multiple(
                invoice_service.repository,
                list_payments=AsyncMock(return_value=payments or []),
                list_monero_payments=AsyncMock(return_value=monero_payments or []),
                list_stray_payments=AsyncMock(return_value=[]),
                list_sweep_events=AsyncMock(return_value=[]),
            ),
            patch.multiple(
                invoice_service.price_quote_service,
                find_chain_prices=AsyncMock(return_value=None),
                find_latest_quote=AsyncMock(return_value=None),
            ),
            patch.object(
                invoice_service.settlement_service, "list_operations_for_invoices", AsyncMock(return_value=[])
            ),
        ):
            snapshot = await invoice_service.load_snapshot(invoice)
        return present_public_invoice(snapshot)

    def build_payment(self) -> InvoicePayment:
        payment_hash = "0x" + "33" * 32
        return InvoicePayment(
            invoice_id="inv_1",
            transaction_hash=payment_hash,
            log_index=0,
            transaction_index=0,
            sender=self.receiver_address,
            sender_has_code=False,
            amount_base_units=5_000_000,
            block_number=10,
            block_hash=payment_hash,
            final=True,
        )

    async def test_a_paid_invoice_reads_the_same_with_its_network_off(self) -> None:
        paid_invoice = self.build_invoice(InvoiceStatus.PAID)
        payments = [self.build_payment()]
        with_network = await self.present(paid_invoice, enabled_chains="polygon", payments=payments)
        without_network = await self.present(paid_invoice, enabled_chains="", payments=payments)
        self.assertFalse(with_network.is_network_off)
        self.assertTrue(without_network.is_network_off)
        self.assertEqual(without_network.payments[0].amount, "5")
        self.assertIsNone(without_network.payment_uri)
        unchanged_fields = set(InvoicePublicResponse.model_fields) - {"is_network_off", "payment_uri"}
        for field_name in unchanged_fields:
            with self.subTest(field_name=field_name):
                self.assertEqual(getattr(without_network, field_name), getattr(with_network, field_name))

    async def test_an_open_invoice_shows_no_address_while_its_network_is_off(self) -> None:
        for status in (InvoiceStatus.AWAITING_PAYMENT, InvoiceStatus.CONFIRMING, InvoiceStatus.UNDERPAID):
            with self.subTest(status=status):
                open_invoice = self.build_invoice(status)
                shown = await self.present(open_invoice, enabled_chains="arbitrum")
                self.assertTrue(shown.is_network_off)
                self.assertEqual(shown.chain.name if shown.chain else None, "Polygon")
                self.assertEqual(shown.amount_due, "5")
                self.assertIsNone(shown.deposit_address)
                self.assertIsNone(shown.payment_uri)
                back_on = await self.present(open_invoice, enabled_chains="polygon")
                self.assertEqual(back_on.deposit_address, self.deposit_address)
                self.assertIsNotNone(back_on.payment_uri)

    async def test_a_choice_is_off_only_once_every_offered_network_is(self) -> None:
        invoice = self.build_invoice(InvoiceStatus.AWAITING_ASSET)
        invoice.offered_assets_by_chain = {"polygon": ["USDC"], "arbitrum": ["USDC"]}
        invoice.fiat_currency, invoice.fiat_amount, invoice.crypto_amount_base_units = "USD", Decimal(5), None
        still_payable = await self.present(invoice, enabled_chains="arbitrum")
        self.assertFalse(still_payable.is_network_off)
        self.assertEqual([option.chain.id for option in still_payable.payment_options], ["arbitrum"])
        self.assertTrue((await self.present(invoice, enabled_chains="monero")).is_network_off)

    async def test_a_monero_invoice_keeps_its_payment(self) -> None:
        invoice = self.build_invoice(InvoiceStatus.PAID, chain_key="monero", asset_symbol="XMR")
        invoice.received_base_units = invoice.amount_due_base_units = 10**12
        monero_payment = MoneroPayment(
            invoice_id="inv_1", txid="44" * 32, amount_piconero=10**12, block_height=5, first_seen_at=self.now
        )
        with patch("app.payments.invoices.invoice_presenter.is_credited", return_value=True):
            with_network = await self.present(invoice, enabled_chains="monero", monero_payments=[monero_payment])
            without_network = await self.present(invoice, enabled_chains="polygon", monero_payments=[monero_payment])
        self.assertEqual([payment.amount for payment in without_network.payments], ["1"])
        self.assertEqual(without_network.payments, with_network.payments)
        self.assertEqual(without_network.confirmations, with_network.confirmations)

    async def test_the_export_keeps_every_row(self) -> None:
        invoice = self.build_invoice(InvoiceStatus.PAID)
        batch = Mock(
            payments_by_invoice={"inv_1": [self.build_payment()]},
            stray_payments_by_invoice={},
            monero_payments_by_invoice={},
            operations_by_invoice={},
            sweep_events_by_deposit={},
            quotes_by_invoice={"inv_1": []},
        )
        rows_by_enabled_chains = {
            enabled_chains: InvoiceExportService(
                session_factory=Mock(), redis=AsyncMock(), wiring=build_wiring(read_chains(enabled_chains))
            ).build_invoice_rows(invoice, batch=batch)
            for enabled_chains in ("polygon", "")
        }
        self.assertEqual([row["row_kind"] for row in rows_by_enabled_chains[""]], ["invoice", "payment"])
        self.assertEqual(rows_by_enabled_chains[""], rows_by_enabled_chains["polygon"])
