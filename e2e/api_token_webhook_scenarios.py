"""Fork e2e scenario of ``polygon_fork_flow.py``: an account's own server with an API token and a webhook."""

import asyncio
import re
import secrets
import time

from account_settings_page import AccountSettingsPage
from eth_account import Account
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from json_documents import JSONDocuments
from playwright.async_api import async_playwright, expect
from signed_webhook_deliveries import SignedWebhookDeliveries

PUBLIC_EVENT_ID_PATTERN = re.compile(r"evt_[1-9A-HJ-NP-Za-km-z]{22}")


class APITokenWebhookScenarios:
    """Invoices by bearer token, signed deliveries and the public event ids."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.webhook_receiver = stack.webhook_receiver
        self.passkey_session = stack.passkey_session
        self.deliveries = SignedWebhookDeliveries(stack)
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    async def scenario_api_token_invoice_paid_with_signed_webhook(self) -> dict[str, object]:
        """A fresh account makes an API token and sets a webhook on /settings; its server's bearer token creates an
        invoice with an order_id (a repeat returns the same one), the payment's ``invoice.paid`` arrives signed, again
        under the same webhook-id after a 500, and a revoked token gets 401."""
        payout_address = Account.create().address
        await self.deliveries.start_receiver()
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                try:
                    page = await (await browser.new_context()).new_page()
                    await self.passkey_session.add_virtual_authenticator(page)
                    await self.passkey_session.sign_up_on_page(
                        page, username=self.stack.create_username(), payout_address=payout_address
                    )
                    await page.goto(f"{self.stack.addresses.public_base_url}/settings")
                    api_token = await AccountSettingsPage(page).make_api_token()
                    await AccountSettingsPage(page).close_sheet()
                    webhook_secret = await AccountSettingsPage(page).set_webhook(self.webhook_receiver.url)
                    await page.click("#settings_send_test_webhook_button")
                    await expect(page.get_by_test_id("settings_webhook_delivery_row").first).to_be_visible()
                    bearer_headers = {"Authorization": f"Bearer {api_token}"}
                    invoice_fields: dict[str, object] = {
                        "price": {"amount": "5", "currency": "USD"},
                        "accepted_assets": {self.network.chain_key: ["USDC"]},
                        "note": "e2e api token",
                        "order_id": f"shop-order-{secrets.token_hex(4)}",
                        "metadata": {"customer_id": 42},
                    }
                    invoice = await self.check_api_token_invoice_routes(
                        bearer_headers=bearer_headers, invoice_fields=invoice_fields
                    )
                    invoice_id = str(invoice["id"])
                    self.checks.require(
                        invoice["destination_address"] == payout_address,
                        message="token invoice does not pay the payout address",
                    )
                    payer = self.payer.address
                    await self.chain.fund_with_usdc(payer, base_units=10 * self.network.usdc_base_units)
                    amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
                    await self.chain.wait_for_receipt(
                        await self.chain.send_transaction(
                            sender=payer,
                            to=self.network.usdc_address,
                            data=self.chain.build_erc20_transfer_data(
                                str(invoice["deposit_address"]), base_units=amount_base_units
                            ),
                        )
                    )
                    await self.wait_for_bearer_invoice_paid(invoice_id=invoice_id, bearer_headers=bearer_headers)
                    delivery_summary = await self.check_signed_webhook_deliveries(
                        webhook_secret=webhook_secret, invoice_fields=invoice_fields, invoice_id=invoice_id
                    )
                    await self.check_public_event_ids(
                        bearer_headers=bearer_headers,
                        invoice_paid_webhook_id=str(delivery_summary["invoice_paid_webhook_id"]),
                    )
                    await AccountSettingsPage(page).close_sheet()
                    await page.click("#settings_api_tokens_row")
                    await page.get_by_test_id("settings_revoke_api_token_button").click()
                    await page.click("#settings_confirm_revoke_api_token_button")
                    await expect(page.get_by_test_id("settings_api_token_row")).to_have_count(0)
                    revoked_reply = await self.http_client.get(
                        f"{self.api.url}/invoices/{invoice_id}", headers=bearer_headers
                    )
                    self.checks.require(
                        revoked_reply.status_code == 401,
                        message=f"revoked token: {revoked_reply.status_code}, expected 401",
                    )
                    return {"invoice_id": invoice_id, "order_id": invoice_fields["order_id"], **delivery_summary}
                finally:
                    await browser.close()
        finally:
            await self.webhook_receiver.stop()

    async def check_api_token_invoice_routes(
        self, *, bearer_headers: dict[str, str], invoice_fields: dict[str, object]
    ) -> dict[str, object]:
        """Bearer create, a repeat with the same order_id, ``?order_id=``, a cookie-only route, an unknown token, and
        creates with only a ``price`` (USD, then a POL amount)."""
        first_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json=invoice_fields, headers=bearer_headers
        )
        self.checks.require(
            first_reply.status_code == 201, message=f"bearer create: {first_reply.status_code} {first_reply.text}"
        )
        invoice = first_reply.json()
        invoice_id = str(invoice["id"])
        repeat_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json=invoice_fields, headers=bearer_headers
        )
        self.checks.require(
            repeat_reply.status_code == 201 and repeat_reply.json()["id"] == invoice_id,
            message=f"repeated order_id: {repeat_reply.status_code} {repeat_reply.text[:200]}, expected the same invoice",
        )
        found_reply = await self.http_client.get(
            f"{self.api.url}/invoices", params={"order_id": str(invoice_fields["order_id"])}, headers=bearer_headers
        )
        found_invoice_ids = [item["id"] for item in found_reply.json()["items"]]
        self.checks.require(found_invoice_ids == [invoice_id], message=f"?order_id= found {found_invoice_ids}")
        cookie_only_reply = await self.http_client.get(f"{self.api.url}/account/api-tokens", headers=bearer_headers)
        self.checks.require(
            cookie_only_reply.status_code == 401,
            message=f"bearer on a cookie-only route: {cookie_only_reply.status_code}",
        )
        unknown_token_reply = await self.http_client.get(
            f"{self.api.url}/invoices/{invoice_id}", headers={"Authorization": f"Bearer pay_tok_{'A' * 43}"}
        )
        self.checks.require(
            unknown_token_reply.status_code == 401
            and unknown_token_reply.headers.get("www-authenticate", "").startswith("Bearer"),
            message=f"unknown token: {unknown_token_reply.status_code}",
        )
        minimal_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json={"price": {"amount": "5.00", "currency": "USD"}}, headers=bearer_headers
        )
        self.checks.require(
            minimal_reply.status_code == 201, message=f"price only: {minimal_reply.status_code} {minimal_reply.text}"
        )
        minimal_options = [
            (option["chain"]["id"], option["asset"]["symbol"]) for option in minimal_reply.json()["payment_options"]
        ]
        self.checks.require(
            bool(minimal_options) and all(chain_key == self.network.chain_key for chain_key, _ in minimal_options),
            message=f"price only offered {minimal_options}, expected the account's coins on {self.network.chain_key}",
        )
        coin_amount_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json={"price": {"amount": "1", "currency": "POL"}}, headers=bearer_headers
        )
        self.checks.require(
            coin_amount_reply.status_code == 201,
            message=f"POL amount only: {coin_amount_reply.status_code} {coin_amount_reply.text}",
        )
        coin_amount_invoice = coin_amount_reply.json()
        self.checks.require(
            coin_amount_invoice["price"] == {"amount": "1", "currency": "POL"},
            message=f"POL amount only: price {coin_amount_invoice['price']}",
        )
        coin_amount_pair = (coin_amount_invoice["chain"]["id"], (coin_amount_invoice["asset"] or {}).get("symbol"))
        self.checks.require(
            coin_amount_pair == (self.network.chain_key, "POL") and coin_amount_invoice["status"] == "awaiting_payment",
            message=f"POL amount only: {coin_amount_pair} {coin_amount_invoice['status']}, expected POL picked on {self.network.chain_key}",
        )
        return invoice

    async def wait_for_bearer_invoice_paid(
        self, *, invoice_id: str, bearer_headers: dict[str, str]
    ) -> dict[str, object]:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            invoice_reply = await self.http_client.get(f"{self.api.url}/invoices/{invoice_id}", headers=bearer_headers)
            self.checks.require(invoice_reply.status_code == 200, message=f"bearer read: {invoice_reply.status_code}")
            invoice = invoice_reply.json()
            if invoice["status"] == "paid":
                return invoice
            self.checks.require(
                time.monotonic() < deadline, message=f"{invoice_id}: not paid in {SCENARIO_TIMEOUT_SECONDS} s"
            )
            await asyncio.sleep(1)

    async def check_signed_webhook_deliveries(
        self, *, webhook_secret: str, invoice_fields: dict[str, object], invoice_id: str
    ) -> dict[str, object]:
        """``invoice.paid`` answered 500 then delivered again under the same webhook-id; every delivery verifies."""
        records = await self.webhook_receiver.wait_for_records(
            description="invoice.paid delivered after a 500",
            condition=lambda records: (
                [
                    record["answered_status"]
                    for record in self.webhook_receiver.select_records(records, event_type="invoice.paid")
                ]
                == [500, 204]
            ),
        )
        paid_records = self.webhook_receiver.select_records(records, event_type="invoice.paid")
        test_records = self.webhook_receiver.select_records(records, event_type="webhook.test")
        self.checks.require(len(test_records) == 1, message=f"{len(test_records)} webhook.test deliveries, expected 1")
        paid_webhook_ids = self.deliveries.read_webhook_ids(paid_records)
        self.checks.require(
            len(paid_webhook_ids) == 1, message=f"invoice.paid retried under webhook-ids {paid_webhook_ids}"
        )
        self.deliveries.check_signatures(records, webhook_secret=webhook_secret)
        self.checks.require(
            all(record["path"] == "/hooks/pay?source=e2e" for record in records),
            message="a delivery lost the URL's path",
        )
        paid_event_data = self.documents.read_object(self.webhook_receiver.read_body(paid_records[-1]), "data")
        self.checks.require(
            set(paid_event_data) == {"invoice"}, message=f"invoice.paid data holds {sorted(paid_event_data)}"
        )
        paid_data = self.documents.read_object(paid_event_data, "invoice")
        self.checks.require(
            paid_data["id"] == invoice_id
            and paid_data["order_id"] == invoice_fields["order_id"]
            and paid_data["metadata"] == invoice_fields["metadata"]
            and paid_data["status"] == "paid",
            message=f"invoice.paid data: {paid_data.get('id')} {paid_data.get('order_id')} {paid_data.get('status')}",
        )
        return {
            "invoice_paid_webhook_id": paid_webhook_ids.pop(),
            "invoice_paid_answered_statuses": [record["answered_status"] for record in paid_records],
            "received": [
                (self.webhook_receiver.read_record_type(record), record["answered_status"]) for record in records
            ],
        }

    async def check_public_event_ids(self, *, bearer_headers: dict[str, str], invoice_paid_webhook_id: str) -> None:
        """Events go out under random ``evt_`` ids: the token's ``GET /events`` names ``invoice.paid`` by the webhook-id it
        was sent with and pages by the last event's id (an unknown one is 400); the stream catches up at once on a
        ``Last-Event-ID`` that is not an ``evt_`` id, starts over on an unknown one and resumes after one it sent."""
        events_reply = await self.http_client.get(f"{self.api.url}/events", headers=bearer_headers)
        self.checks.require(
            events_reply.status_code == 200, message=f"GET /events by token: {events_reply.status_code}"
        )
        event_ids = [str(event["id"]) for event in events_reply.json()["items"]]
        self.checks.require(
            all(PUBLIC_EVENT_ID_PATTERN.fullmatch(event_id) for event_id in event_ids),
            message=f"event ids {event_ids[:5]}",
        )
        self.checks.require(
            invoice_paid_webhook_id in event_ids, message=f"webhook-id {invoice_paid_webhook_id} is not an event id"
        )
        first_page_reply = await self.http_client.get(
            f"{self.api.url}/events", params={"limit": 1}, headers=bearer_headers
        )
        next_cursor = str(first_page_reply.json()["next_cursor"])
        first_page_event_id = first_page_reply.json()["items"][0]["id"]
        self.checks.require(
            next_cursor == first_page_event_id and PUBLIC_EVENT_ID_PATTERN.fullmatch(next_cursor) is not None,
            message=f"next_cursor {next_cursor}, page event {first_page_event_id}",
        )
        older_page_reply = await self.http_client.get(
            f"{self.api.url}/events", params={"limit": 1, "cursor": next_cursor}, headers=bearer_headers
        )
        older_event_ids = [event["id"] for event in older_page_reply.json().get("items", [])]
        self.checks.require(
            older_page_reply.status_code == 200
            and len(older_event_ids) == 1
            and older_event_ids[0] != next_cursor
            and older_event_ids[0] in event_ids,
            message=f"page after {next_cursor}: {older_page_reply.text[:200]}",
        )
        unknown_cursor_reply = await self.http_client.get(
            f"{self.api.url}/events", params={"cursor": "evt_" + "1" * 22}, headers=bearer_headers
        )
        self.checks.require(
            unknown_cursor_reply.status_code == 400, message=f"unknown event cursor: {unknown_cursor_reply.status_code}"
        )
        # Not an evt_ id (a tab from before random ids): caught up at once, with no backlog.
        for malformed_last_event_id in ("1", "evt_not-an-id"):
            caught_up = await self.read_stream_until_caught_up(last_event_id=malformed_last_event_id)
            self.checks.require(
                caught_up["sent_ids"] == [] and caught_up["latest_event_id"] is None,
                message=f"Last-Event-ID {malformed_last_event_id!r}: {caught_up}",
            )
        # Well formed but not one of the account's events: a first connect.
        caught_up = await self.read_stream_until_caught_up(last_event_id="evt_" + "1" * 22)
        sent_ids = [str(sent_id) for sent_id in self.documents.read_list(caught_up, "sent_ids")]
        self.checks.require(
            all(PUBLIC_EVENT_ID_PATTERN.fullmatch(sent_id) for sent_id in sent_ids),
            message=f"unknown id sent {sent_ids[:3]}",
        )
        if caught_up["latest_event_id"] is not None:
            resumed = await self.read_stream_until_caught_up(last_event_id=str(caught_up["latest_event_id"]))
            self.checks.require(
                PUBLIC_EVENT_ID_PATTERN.fullmatch(str(resumed["latest_event_id"])) is not None,
                message=f"resumed after {caught_up['latest_event_id']}: {resumed}",
            )

    async def read_stream_until_caught_up(self, *, last_event_id: str) -> dict[str, object]:
        """Opens the operator account's event stream with that ``Last-Event-ID`` and reads to ``caught_up``: the SSE ids
        sent before it and its ``latest_event_id``."""
        sent_ids: list[str] = []
        stream_headers = {**self.api.account_headers, "Last-Event-ID": last_event_id}
        async with self.http_client.stream(
            "GET", f"{self.api.url}/events/stream", headers=stream_headers, timeout=30
        ) as reply:
            self.checks.require(
                reply.status_code == 200, message=f"stream with Last-Event-ID {last_event_id!r}: {reply.status_code}"
            )
            event_name = ""
            async for line in reply.aiter_lines():
                if line.startswith("event:"):
                    event_name = line.removeprefix("event:").strip()
                elif line.startswith("id:"):
                    sent_ids.append(line.removeprefix("id:").strip())
                elif line.startswith("data:") and event_name == "caught_up":
                    return {
                        "sent_ids": sent_ids,
                        **self.documents.object_reader.validate_json(line.removeprefix("data:")),
                    }
        raise AssertionError("the event stream ended before caught_up")
