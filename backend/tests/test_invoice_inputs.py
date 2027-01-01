from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from fastapi.exceptions import RequestValidationError
from pydantic import JsonValue, ValidationError

from app.payments.invoice_schedules.configuration import InvoiceScheduleSettings
from app.payments.invoice_schedules.models import CreateScheduleRequest
from app.payments.invoices.configuration import find_operator_alert_account_id, read_invoice_settings
from app.payments.invoices.invoice_rules import check_invoice_terms, check_metadata, read_time_near_now
from app.payments.invoices.models import CreateInvoiceRequest, SetMoneroWalletRequest
from app.payments.payment_links.models import CreatePaymentLinkRequest
from app.shared.configuration import read_application_settings


class ConfigurationTests(TestCase):
    def test_operator_accounts_preserve_order_and_bigint_range(self) -> None:
        with patch.dict("os.environ", {"PAY_INVOICE_SALT_SEED": "ab" * 32}, clear=True):
            self.assertIsNone(find_operator_alert_account_id(read_invoice_settings()))
            with patch.dict("os.environ", {"PAY_OPERATOR_ACCOUNT_IDS": " 07, , 2, 9223372036854775807,"}):
                settings = read_invoice_settings()
            self.assertEqual(settings.operator_account_ids, (7, 2, 2**63 - 1))
            self.assertEqual(find_operator_alert_account_id(settings), 7)

    def test_bad_operator_accounts_stop_startup(self) -> None:
        for value in ("1,1", "1, 01", "0", "-2", "1.5", "1_2", "\N{FULLWIDTH DIGIT TWO}", str(2**63)):
            with (
                self.subTest(value=value),
                patch.dict(
                    "os.environ", {"PAY_INVOICE_SALT_SEED": "ab" * 32, "PAY_OPERATOR_ACCOUNT_IDS": value}, clear=True
                ),
                self.assertRaisesRegex(ValueError, "PAY_OPERATOR_ACCOUNT_IDS"),
            ):
                read_invoice_settings()

    def test_public_origin_is_checked_and_trimmed_at_startup(self) -> None:
        with patch.dict("os.environ", {"DATABASE_URL": "local", "REDIS_URL": "local"}, clear=True):
            with patch.dict("os.environ", {"PAY_PUBLIC_BASE_URL": " HTTP://localhost:18080/// "}):
                self.assertEqual(read_application_settings().public_base_url, "HTTP://localhost:18080")
            for value in ("https://", "https://[", "https://:8080", "ftp://shop.example"):
                with (
                    self.subTest(value=value),
                    patch.dict("os.environ", {"PAY_PUBLIC_BASE_URL": value}),
                    self.assertRaises(ValueError),
                ):
                    read_application_settings()

    def test_billing_interval_defaults_to_fifteen_seconds(self) -> None:
        with patch.dict("os.environ", clear=True):
            self.assertEqual(InvoiceScheduleSettings().scheduled_invoice_pass_interval_seconds, 15)
            interval_setting = "PAY_SCHEDULED_INVOICE_PASS_INTERVAL_SECONDS"
            with patch.dict("os.environ", {interval_setting: "1"}):
                self.assertEqual(InvoiceScheduleSettings().scheduled_invoice_pass_interval_seconds, 1)
            with patch.dict("os.environ", {interval_setting: "0"}), self.assertRaises(ValidationError):
                InvoiceScheduleSettings()


class InvoiceInputTests(TestCase):
    def test_request_variants_keep_their_own_fields(self) -> None:
        terms = {"price": {"amount": "5", "currency": "USD"}, "return_url": "https://shop.example"}
        invoice = CreateInvoiceRequest.model_validate({**terms, "order_id": "cart"})
        schedule = CreateScheduleRequest.model_validate({**terms, "interval": "daily"})
        link = CreatePaymentLinkRequest.model_validate({**terms, "quantity": 3})
        self.assertEqual(invoice.return_url, schedule.return_url)
        self.assertEqual(invoice.return_url, link.return_url)
        with self.assertRaises(ValidationError):
            CreateScheduleRequest.model_validate({**terms, "interval": "daily", "order_id": "cart"})
        with self.assertRaises(ValidationError):
            CreatePaymentLinkRequest.model_validate({**terms, "quantity": 3, "metadata": {}})

    def test_shop_links_require_an_http_host_on_all_three_requests(self) -> None:
        price = {"amount": "5", "currency": "USD"}
        url = "https://[::1]:8000/back?a=%2F&b=3"
        invoice = CreateInvoiceRequest.model_validate({"price": price, "success_url": url})
        check_invoice_terms(invoice)
        self.assertEqual(invoice.success_url, url)
        for invalid in ("data:text/plain,abc", "javascript:alert(1)", "https://:443", "https://[:::]", "http://["):
            requests = (
                ("success_url", CreateInvoiceRequest.model_validate({"price": price, "success_url": invalid})),
                (
                    "return_url",
                    CreateScheduleRequest.model_validate({"price": price, "return_url": invalid, "interval": "daily"}),
                ),
                (
                    "return_url",
                    CreatePaymentLinkRequest.model_validate({"price": price, "return_url": invalid, "quantity": 2}),
                ),
            )
            for field, request in requests:
                with self.subTest(field=field, url=invalid), self.assertRaises(RequestValidationError) as failure:
                    check_invoice_terms(request)
                self.assertEqual(failure.exception.errors()[0]["loc"], ("body", field))
                self.assertNotIn(invalid, str(failure.exception))

    def test_invalid_metadata_names_the_field_without_echoing_its_contents(self) -> None:
        check_metadata({"order": ["x" * 500, None, 0]})
        invalid_metadata: list[dict[str, JsonValue]] = [
            {"order": [{"bad\x00key": 1}]},
            {"order": ["x" * 501]},
            {"order": [float("inf")]},
            {"order": ["x" * 500] * 17},
        ]
        for metadata in invalid_metadata:
            with self.subTest(), self.assertRaises(RequestValidationError) as failure:
                check_metadata(metadata)
            self.assertEqual(failure.exception.errors()[0]["loc"], ("body", "metadata"))
            self.assertNotIn("order", str(failure.exception))

    def test_naive_times_are_utc_and_extreme_years_name_the_field(self) -> None:
        now = datetime.now(UTC)
        self.assertEqual(read_time_near_now(now.replace(tzinfo=None), field="starts_at"), now)
        with self.assertRaises(RequestValidationError) as failure:
            read_time_near_now(now + timedelta(days=2000), field="ends_at")
        self.assertEqual(failure.exception.errors()[0]["loc"], ("body", "ends_at"))

    def test_view_key_is_checked_and_masked(self) -> None:
        fields = {"chain_id": "monero", "primary_address": "example", "credential": {}}
        key = "aB" * 32
        request = SetMoneroWalletRequest.model_validate({**fields, "private_view_key": key})
        self.assertNotIn(key, repr(request))
        self.assertNotIn(key, request.model_dump_json())
        self.assertEqual(request.private_view_key.get_secret_value(), key)
        schema = SetMoneroWalletRequest.model_json_schema()["properties"]["private_view_key"]
        self.assertTrue(schema["writeOnly"])
        self.assertEqual(schema["format"], "password")
        for invalid in (key[:-1], key + "\n", "z" * 64):
            with self.subTest(), self.assertRaises(ValidationError):
                SetMoneroWalletRequest.model_validate({**fields, "private_view_key": invalid})
