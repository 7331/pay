"""Fork e2e scenarios of ``polygon_fork_flow.py``: an account's own server, with an API token, a webhook and an
invoice's own callback."""

import re
import secrets

from account_passkey_session import AccountSettingsPage
from eth_account import Account
from fork_stack import ForkStack
from json_documents import JSONDocuments
from playwright.async_api import expect

PUBLIC_EVENT_ID_PATTERN = re.compile(r"evt_[1-9A-HJ-NP-Za-km-z]{22}")
# The webhook's event rule, as backend/app/payments/account_events/enums.py writes it (this script talks to the API from
# outside and cannot import it): keep the prefixes the same as there.
WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE: tuple[str, ...] = ("deposit_address.",)


class APITokenScenarios:
    """Invoices by bearer token, signed deliveries and the public event ids; a token's invoice actions, quantity links
    and events, and ``invoice.paid`` at the invoice's callback URL."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.webhook_receiver = stack.webhook_receiver
        self.passkey_session = stack.passkey_session
        self.documents = JSONDocuments()
        self.webhook_payer = stack.accounts.create()
        self.callback_payer = stack.accounts.create()

    async def scenario_api_token_invoice_paid_with_signed_webhook(self) -> dict[str, object]:
        """A fresh account makes an API token and sets a webhook on /settings; its server's bearer token creates an
        invoice with an order_id (a repeat returns the same one), the payment's ``invoice.paid`` arrives signed, again
        under the same webhook-id after a 500, and a revoked token gets 401."""
        payout_address = Account.create().address
        await self.webhook_receiver.start_failing_once()
        try:
            async with self.passkey_session.open_new_account_page(
                username=self.stack.create_username(), payout_address=payout_address
            ) as page:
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
                payer = self.webhook_payer.address
                await self.chain.fund_with_usdc(payer, base_units=10 * self.network.usdc_base_units)
                amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
                await self.chain.pay_usdc(str(invoice["deposit_address"]), sender=payer, base_units=amount_base_units)
                await self.api.wait_for_invoice(
                    invoice_id,
                    description="paid",
                    condition=lambda current: current["status"] == "paid",
                    headers=bearer_headers,
                )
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
            and unknown_token_reply.headers["www-authenticate"].startswith("Bearer"),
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
        coin_amount_pair = (coin_amount_invoice["chain"]["id"], coin_amount_invoice["asset"]["symbol"])
        self.checks.require(
            coin_amount_pair == (self.network.chain_key, "POL") and coin_amount_invoice["status"] == "awaiting_payment",
            message=f"POL amount only: {coin_amount_pair} {coin_amount_invoice['status']}, expected POL picked on {self.network.chain_key}",
        )
        return invoice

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
        paid_webhook_ids = self.webhook_receiver.read_webhook_ids(paid_records)
        self.checks.require(
            len(paid_webhook_ids) == 1, message=f"invoice.paid retried under webhook-ids {paid_webhook_ids}"
        )
        self.webhook_receiver.check_signatures(records, webhook_secret=webhook_secret)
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
        """Events go out under random ``evt_`` ids: the token's ``GET /events`` names ``invoice.paid`` by the webhook-id
        it was sent with and pages by the last event's id (an unknown one is 400); the stream catches up at once on a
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
        older_event_ids = [event["id"] for event in older_page_reply.json()["items"]]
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

    async def scenario_api_token_merchant_routes_and_invoice_callback(self) -> dict[str, object]:
        """A fresh account's API token: a ``callback_url`` is an error before the account has a webhook and taken after;
        the invoice's answer carries ``return_url``, ``success_url`` and ``callback_url`` (the payer's view no
        callback); paid, ``invoice.paid`` reaches the callback signed with the webhook secret beside the webhook's own
        copy. The token cancels an invoice, accepts a short payment, makes, lists, reads and closes a quantity link and
        reads only invoice events; the float refund and webhook routes still answer it 401."""
        payout_address = Account.create().address
        await self.webhook_receiver.start_failing_once()
        try:
            async with self.passkey_session.open_new_account_page(
                username=self.stack.create_username(), payout_address=payout_address
            ) as page:
                await page.goto(f"{self.stack.addresses.public_base_url}/settings")
                api_token = await AccountSettingsPage(page).make_api_token()
                await AccountSettingsPage(page).close_sheet()
                bearer_headers = {"Authorization": f"Bearer {api_token}"}
                callback_path = f"/hooks/callback?order=e2e-{secrets.token_hex(4)}"
                invoice_fields: dict[str, object] = {
                    "price": {"amount": "5", "currency": "USD"},
                    "accepted_assets": {self.network.chain_key: ["USDC"]},
                    "note": "e2e callback",
                    "return_url": "https://shop.example/cart",
                    "success_url": "https://shop.example/thanks",
                    "callback_url": f"http://{self.webhook_receiver.container_name}:8080{callback_path}",
                }
                no_webhook_reply = await self.http_client.post(
                    f"{self.api.url}/invoices", json=invoice_fields, headers=bearer_headers
                )
                self.checks.require(
                    no_webhook_reply.status_code == 400
                    and no_webhook_reply.json()["detail"] == "callback_url_needs_webhook",
                    message=f"callback_url with no webhook: {no_webhook_reply.status_code} {no_webhook_reply.text[:200]}",
                )
                webhook_secret = await AccountSettingsPage(page).set_webhook(self.webhook_receiver.url)
                await AccountSettingsPage(page).close_sheet()
                bad_callback_reply = await self.http_client.post(
                    f"{self.api.url}/invoices",
                    json={**invoice_fields, "callback_url": "ftp://shop.example/hook"},
                    headers=bearer_headers,
                )
                self.checks.require(
                    bad_callback_reply.status_code == 400,
                    message=f"ftp callback_url: {bad_callback_reply.status_code} {bad_callback_reply.text[:200]}",
                )
                create_reply = await self.http_client.post(
                    f"{self.api.url}/invoices", json=invoice_fields, headers=bearer_headers
                )
                self.checks.require(
                    create_reply.status_code == 201,
                    message=f"token create: {create_reply.status_code} {create_reply.text}",
                )
                invoice = create_reply.json()
                invoice_id = str(invoice["id"])
                self.checks.require(
                    (invoice["return_url"], invoice["success_url"], invoice["callback_url"])
                    == (
                        invoice_fields["return_url"],
                        invoice_fields["success_url"],
                        invoice_fields["callback_url"],
                    ),
                    message=f"account view urls: {invoice['return_url']} {invoice['success_url']} {invoice['callback_url']}",
                )
                public_invoice = await self.api.read_public_invoice(invoice_id)
                self.checks.require(
                    public_invoice["success_url"] == invoice_fields["success_url"]
                    and public_invoice["return_url"] == invoice_fields["return_url"]
                    and "callback_url" not in public_invoice,
                    message=f"public view urls: {sorted(key for key in public_invoice if key.endswith('_url'))}",
                )
                action_summary = await self.check_token_invoice_actions(bearer_headers=bearer_headers)
                payment_link_id = await self.check_token_payment_link_routes(bearer_headers=bearer_headers)
                payer = self.callback_payer.address
                await self.chain.pay_usdc(
                    str(invoice["deposit_address"]),
                    sender=payer,
                    base_units=self.chain.to_base_units(str(invoice["amount_due"]), decimals=6),
                )
                await self.api.wait_for_invoice(
                    invoice_id,
                    description="paid",
                    condition=lambda current: current["status"] == "paid",
                    headers=bearer_headers,
                )
                callback_summary = await self.check_invoice_callback_delivered(
                    webhook_secret=webhook_secret, invoice_id=invoice_id, callback_path=callback_path
                )
                events_reply = await self.http_client.get(
                    f"{self.api.url}/events", params={"limit": 200}, headers=bearer_headers
                )
                self.checks.require(
                    events_reply.status_code == 200, message=f"token events: {events_reply.status_code}"
                )
                events = events_reply.json()["items"]
                event_pairs = {(event["invoice_id"], event["type"]) for event in events}
                self.checks.require(
                    all(self.is_event_the_webhook_sends(event) for event in events),
                    message=f"a token read an event the webhook does not send: {sorted(event_pairs)}",
                )
                self.checks.require(
                    (action_summary["cancelled_invoice_id"], "invoice.cancelled") in event_pairs
                    and (invoice_id, "invoice.paid") in event_pairs,
                    message=f"token events: {sorted(event_pairs)}",
                )
                return {"invoice_id": invoice_id, "payment_link_id": payment_link_id, **action_summary,
                        **callback_summary, "token_event_count": len(events)}  # fmt: skip
        finally:
            await self.webhook_receiver.stop()

    async def check_token_invoice_actions(self, *, bearer_headers: dict[str, str]) -> dict[str, object]:
        """By the token: cancel an unpaid invoice, and accept a short USDC payment as paid."""
        base_fields: dict[str, object] = {
            "price": {"amount": "5", "currency": "USD"},
            "accepted_assets": {self.network.chain_key: ["USDC"]},
        }
        cancelled_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json={**base_fields, "note": "e2e token cancel"}, headers=bearer_headers
        )
        self.checks.require(
            cancelled_reply.status_code == 201,
            message=f"token create: {cancelled_reply.status_code} {cancelled_reply.text}",
        )
        cancelled_invoice_id = str(cancelled_reply.json()["id"])
        cancel_reply = await self.http_client.post(
            f"{self.api.url}/invoices/{cancelled_invoice_id}/cancel", headers=bearer_headers
        )
        self.checks.require(
            cancel_reply.status_code == 200 and cancel_reply.json()["status"] == "cancelled",
            message=f"token cancel: {cancel_reply.status_code} {cancel_reply.text[:200]}",
        )
        partial_reply = await self.http_client.post(
            f"{self.api.url}/invoices", json={**base_fields, "note": "e2e token partial"}, headers=bearer_headers
        )
        partial_invoice = partial_reply.json()
        partial_invoice_id = str(partial_invoice["id"])
        payer = self.callback_payer.address
        await self.chain.fund_with_usdc(payer, base_units=20 * self.network.usdc_base_units)
        await self.chain.pay_usdc(
            str(partial_invoice["deposit_address"]), sender=payer, base_units=2 * self.network.usdc_base_units
        )
        await self.api.wait_for_invoice(
            partial_invoice_id,
            description="underpaid",
            condition=lambda current: current["status"] == "underpaid",
            headers=bearer_headers,
        )
        accept_reply = await self.http_client.post(
            f"{self.api.url}/invoices/{partial_invoice_id}/accept-partial-payment", headers=bearer_headers
        )
        accepted_invoice = accept_reply.json()
        self.checks.require(
            accept_reply.status_code == 200
            and accepted_invoice["status"] == "paid"
            and accepted_invoice["is_partial_payment_accepted"],
            message=f"token accept-partial-payment: {accept_reply.status_code} {accept_reply.text[:200]}",
        )
        refund_reply = await self.http_client.post(
            f"{self.api.url}/invoices/{partial_invoice_id}/refunds",
            json={"to_address": payer, "amount": "1"},
            headers=bearer_headers,
        )
        self.checks.require(
            refund_reply.status_code == 401, message=f"token on the float refund route: {refund_reply.status_code}"
        )
        webhook_change_reply = await self.http_client.post(
            f"{self.api.url}/account/webhook/change-options", json={}, headers=bearer_headers
        )
        self.checks.require(
            webhook_change_reply.status_code == 401,
            message=f"token on the webhook change: {webhook_change_reply.status_code}",
        )
        return {"cancelled_invoice_id": cancelled_invoice_id, "accepted_partial_invoice_id": partial_invoice_id}

    async def check_token_payment_link_routes(self, *, bearer_headers: dict[str, str]) -> str:
        """By the token: create a quantity link, list it, read it and close it."""
        create_reply = await self.http_client.post(
            f"{self.api.url}/payment-links",
            headers=bearer_headers,
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {self.network.chain_key: ["USDC"]},
                "quantity": 2,
                "note": "e2e token link",
            },
        )
        self.checks.require(
            create_reply.status_code == 201,
            message=f"token link create: {create_reply.status_code} {create_reply.text}",
        )
        payment_link_id = str(create_reply.json()["id"])
        list_reply = await self.http_client.get(f"{self.api.url}/payment-links", headers=bearer_headers)
        listed_ids = [payment_link["id"] for payment_link in list_reply.json()["items"]]
        self.checks.require(
            payment_link_id in listed_ids, message=f"token link list: {list_reply.status_code} {listed_ids}"
        )
        read_reply = await self.http_client.get(
            f"{self.api.url}/payment-links/{payment_link_id}", headers=bearer_headers
        )
        self.checks.require(
            read_reply.status_code == 200 and read_reply.json()["slots_left"] == 2,
            message=f"token link read: {read_reply.status_code} {read_reply.text[:200]}",
        )
        close_reply = await self.http_client.post(
            f"{self.api.url}/payment-links/{payment_link_id}/close", headers=bearer_headers
        )
        self.checks.require(
            close_reply.status_code == 200 and close_reply.json()["status"] == "closed",
            message=f"token link close: {close_reply.status_code} {close_reply.text[:200]}",
        )
        return payment_link_id

    def is_event_the_webhook_sends(self, event: dict[str, object]) -> bool:
        return event["invoice_id"] is not None or str(event["type"]).startswith(
            WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE
        )

    def read_delivered_invoice_id(self, record: dict[str, object]) -> object:
        return self.documents.read_value(self.webhook_receiver.read_body(record), "data", "invoice", "id")

    async def check_invoice_callback_delivered(
        self, *, webhook_secret: str, invoice_id: str, callback_path: str
    ) -> dict[str, object]:
        """``invoice.paid`` reaches the invoice's callback URL (after the receiver's one 500 for its webhook-id,
        whichever copy took it) signed with the account webhook's secret, under the same webhook-id as the account
        webhook's copy."""

        def select_this_invoice_paid_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
            """The partly paid invoice's own ``invoice.paid`` goes to the webhook too: only this invoice's count."""
            return [
                record
                for record in self.webhook_receiver.select_records(records, event_type="invoice.paid")
                if self.read_delivered_invoice_id(record) == invoice_id
            ]

        def paid_delivered_to_both(records: list[dict[str, object]]) -> bool:
            paid_records = select_this_invoice_paid_records(records)
            return any(
                record["path"] == callback_path and record["answered_status"] == 204 for record in paid_records
            ) and any(
                record["path"] == self.webhook_receiver.path and record["answered_status"] == 204
                for record in paid_records
            )

        records = await self.webhook_receiver.wait_for_records(
            description="invoice.paid at the callback and the webhook", condition=paid_delivered_to_both
        )
        self.webhook_receiver.check_signatures(records, webhook_secret=webhook_secret)
        callback_records = [record for record in records if record["path"] == callback_path]
        self.checks.require(
            all(self.read_delivered_invoice_id(record) == invoice_id for record in callback_records),
            message="a callback for another invoice",
        )
        paid_webhook_ids = self.webhook_receiver.read_webhook_ids(select_this_invoice_paid_records(records))
        self.checks.require(
            len(paid_webhook_ids) == 1, message=f"invoice.paid went out under webhook-ids {paid_webhook_ids}"
        )
        return {"callback_received": [(self.webhook_receiver.read_record_type(record), record["answered_status"])
                                      for record in callback_records],
                "invoice_paid_webhook_id": paid_webhook_ids.pop()}  # fmt: skip
