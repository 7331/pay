"""Fork e2e scenario of ``polygon_fork_flow.py``: the merchant routes an API token may use and an invoice's own callback."""

import asyncio
from collections.abc import Callable
import secrets
import time

from account_settings_page import AccountSettingsPage
from eth_account import Account
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from json_documents import JSONDocuments
from playwright.async_api import async_playwright
from signed_webhook_deliveries import SignedWebhookDeliveries

# The webhook's event rule, as backend/app/payments/account_events/webhook_event_scope.py writes it (this script talks
# to the API from outside and cannot import it): keep the prefixes the same as there.
WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE: tuple[str, ...] = ("deposit_address.",)


class InvoiceCallbackScenarios:
    """A token's invoice actions, quantity links and events, and ``invoice.paid`` at the invoice's callback URL."""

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

    async def scenario_api_token_merchant_routes_and_invoice_callback(self) -> dict[str, object]:
        """A fresh account's API token (2026-10-21): a ``callback_url`` is refused before the account has a webhook and
        taken after; the invoice's answer carries ``return_url``, ``success_url`` and ``callback_url`` (the payer's view no
        callback); paid, ``invoice.paid`` reaches the callback signed with the webhook secret beside the webhook's own copy.
        The token cancels an invoice, accepts a short payment, makes, lists, reads and closes a quantity link and reads
        only invoice events; the float refund and webhook routes still refuse it."""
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
                    payer = self.payer.address
                    await self.chain.wait_for_receipt(
                        await self.chain.send_transaction(
                            sender=payer,
                            to=self.network.usdc_address,
                            data=self.chain.build_erc20_transfer_data(
                                str(invoice["deposit_address"]),
                                base_units=self.chain.to_base_units(str(invoice["amount_due"]), decimals=6),
                            ),
                        )
                    )
                    await self.wait_for_token_invoice(
                        invoice_id=invoice_id,
                        bearer_headers=bearer_headers,
                        condition=lambda current: current["status"] == "paid",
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
                    await browser.close()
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
        payer = self.payer.address
        await self.chain.fund_with_usdc(payer, base_units=20 * self.network.usdc_base_units)
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer,
                to=self.network.usdc_address,
                data=self.chain.build_erc20_transfer_data(
                    str(partial_invoice["deposit_address"]), base_units=2 * self.network.usdc_base_units
                ),
            )
        )
        await self.wait_for_token_invoice(
            invoice_id=partial_invoice_id,
            bearer_headers=bearer_headers,
            condition=lambda current: current["status"] == "underpaid",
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

    async def wait_for_token_invoice(
        self,
        *,
        invoice_id: str,
        bearer_headers: dict[str, str],
        condition: Callable[[dict[str, object]], bool],
    ) -> dict[str, object]:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            invoice_reply = await self.http_client.get(f"{self.api.url}/invoices/{invoice_id}", headers=bearer_headers)
            self.checks.require(invoice_reply.status_code == 200, message=f"bearer read: {invoice_reply.status_code}")
            invoice = invoice_reply.json()
            if condition(invoice):
                return invoice
            self.checks.require(
                time.monotonic() < deadline,
                message=f"{invoice_id}: still {invoice['status']} after {SCENARIO_TIMEOUT_SECONDS} s",
            )
            await asyncio.sleep(1)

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
        """``invoice.paid`` reaches the invoice's callback URL (after the receiver's one 500 for its webhook-id, whichever
        copy took it) signed with the account webhook's secret, under the same webhook-id as the account webhook's copy."""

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
        self.deliveries.check_signatures(records, webhook_secret=webhook_secret)
        callback_records = [record for record in records if record["path"] == callback_path]
        self.checks.require(
            all(self.read_delivered_invoice_id(record) == invoice_id for record in callback_records),
            message="a callback for another invoice",
        )
        paid_webhook_ids = self.deliveries.read_webhook_ids(select_this_invoice_paid_records(records))
        self.checks.require(
            len(paid_webhook_ids) == 1, message=f"invoice.paid went out under webhook-ids {paid_webhook_ids}"
        )
        return {"callback_received": [(self.webhook_receiver.read_record_type(record), record["answered_status"])
                                      for record in callback_records],
                "invoice_paid_webhook_id": paid_webhook_ids.pop()}  # fmt: skip
