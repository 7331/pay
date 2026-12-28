"""Fork e2e scenario for an account's own server (2026-10-21; PLAN.md sections 7, 8.3 and 12), run by
``polygon_fork_flow.py`` after its own and alone with ``--scenario scenario_merchant_operations``:

- ``GET /rates``, signed out: every coin of the fork chain priced in USD and EUR, USDC at exactly 1 (the peg rule),
  with a 30-second public cache header.
- A fresh account makes an API token and sets a webhook on /settings; its token makes a USDC invoice and pays it on
  the fork until it is paid and swept, then an invoice whose note starts with ``=``.
- ``GET /invoices/export.csv`` by the token and by the session cookie: the same CSV, the documented header, the
  invoice's ``invoice``, ``payment`` and ``sweep`` rows with exact amounts and the payer; a formula note neutralised
  (``'=``); a creation window in the future gives the header alone. The payment's ``asset_price_usd`` is 1 or blank:
  anvil's block clock trails the wall clock, so on the fork no quote is live at the block's time and the credit took
  the feed price of the moment, which nothing stores.
- "Send test event" for ``webhook.test``, every invoice event type and every customer address event type
  (``deposit_address.*``, PLAN.md section 17): each arrives signed under the account's secret (Standard Webhooks),
  ``webhook-id`` ``test_...``, the body's ``"is_test": true``, the sample invoice or customer address in that type's
  state; the real ``invoice.paid`` carries no ``is_test`` key; an unknown type is 400; the sample ids read 404.
- A customer address made for ``customer-77`` and paid 5 USDC, for the docs' customer address examples
  (static_deposit_addresses.py makes the requests).
- The developer docs' example responses (frontend/src/pages/developer_docs/developer_docs_responses.json) are
  captured from this run and anonymised (the fork's chain, URLs, addresses, hashes, ids and times replaced); the run
  fails when their shape (every key path and value type) differs from the committed file, so the docs cannot drift
  silently. ``PAY_E2E_WRITE_DOCS_RESPONSES=1`` writes the new capture over the committed file instead; either way the
  capture is kept in the scratch folder.
"""

import asyncio
from decimal import Decimal
import secrets
import time

from docs_responses import DocsResponses
from eth_account import Account
from flow_command import Scenarios
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from invoice_export_check import FORMULA_NOTE, InvoiceExportCheck
from json_documents import JSONDocuments
from merchant_docs_requests import MerchantDocsRequests
from sample_webhook_events import SAMPLE_EVENT_TYPES, SampleWebhookEvents
from static_deposit_addresses import StaticDepositAddresses


class MerchantOperationsScenarios:
    """The scenario of an account's own server."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    def scenarios(self) -> Scenarios:
        return {"scenario_merchant_operations": self.scenario_merchant_operations}

    async def scenario_merchant_operations(self) -> dict[str, object]:
        """Rates, the CSV export, sample webhook events and the docs' example responses, on a fresh account."""
        payout_address = Account.create().address
        rates = await self.check_rates()
        await self.stack.webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(payout_address)
            bearer_headers = merchant.bearer_headers
            order_id = f"customer-77:order-{secrets.token_hex(4)}"
            paid_invoice = await self.create_paid_invoice(order_id, bearer_headers=bearer_headers)
            invoice_id = str(paid_invoice["id"])
            # Made after the paid one, so the docs' first CSV lines stay that invoice's; its note is a formula.
            formula_reply = await self.stack.http_client.post(
                f"{self.stack.api.url}/invoices",
                json={"price": {"amount": "1", "currency": "USD"}, "note": FORMULA_NOTE},
                headers=bearer_headers,
            )
            self.checks.require(
                formula_reply.status_code == 201, message=f"formula note invoice: {formula_reply.status_code}"
            )
            csv_text = await InvoiceExportCheck(self.stack, bearer_headers=bearer_headers).check(
                paid_invoice, session_headers=merchant.session_headers, payer_address=self.payer.address
            )
            sample_events = SampleWebhookEvents(self.stack, merchant=merchant)
            test_delivery = await sample_events.send()
            sample_bodies = await sample_events.check_deliveries(invoice_id)
            expired_order_id = f"order-{secrets.token_hex(4)}"
            shop_order_id = f"order-{secrets.token_hex(4)}"
            docs_requests = MerchantDocsRequests(self.stack, bearer_headers=bearer_headers)
            captured: dict[str, object] = {
                **await docs_requests.capture_invoice_requests(paid_invoice),
                **await docs_requests.capture_merchant_route_requests(
                    expired_order_id=expired_order_id, shop_order_id=shop_order_id
                ),
                **await StaticDepositAddresses(self.stack, bearer_headers=bearer_headers).capture_docs_requests(
                    payer_address=self.payer.address
                ),
                "read_invoice": paid_invoice,
                "list_rates": rates,
                "invoice_export_csv": "".join(csv_text.splitlines(keepends=True)[:4]),
                "test_webhook_event": test_delivery,
                "webhook_events": {event_type: sample_bodies[event_type] for event_type in SAMPLE_EVENT_TYPES},
            }
            docs_responses_path = DocsResponses(self.stack).write(
                captured=captured,
                order_ids={
                    order_id: "customer-77:order-1042",
                    expired_order_id: "order-1042",
                    shop_order_id: "order-1043",
                },
            )
            if len(await self.stack.webhook_receiver.read_records()) < len(SAMPLE_EVENT_TYPES) + 1:
                raise AssertionError("the receiver lost deliveries")
            return {
                "invoice_id": invoice_id,
                "csv_rows": len(csv_text.splitlines()) - 1,
                "sample_event_types": sorted(sample_bodies),
                "docs_responses": str(docs_responses_path),
            }
        finally:
            await self.stack.webhook_receiver.stop()

    async def check_rates(self) -> dict[str, object]:
        chain_key = self.stack.chain.network.chain_key
        reply = await self.stack.http_client.get(f"{self.stack.api.url}/rates")
        self.checks.require(reply.status_code == 200, message=f"GET /rates: {reply.status_code} {reply.text[:200]}")
        self.checks.require(
            reply.headers.get("cache-control") == "public, max-age=10",
            message=f"GET /rates cache-control: {reply.headers.get('cache-control')}",
        )
        rates = reply.json()["items"]
        fork_rates = {rate["asset_symbol"]: rate for rate in rates if rate["chain_id"] == chain_key}
        fork_asset_symbols = [asset["symbol"] for asset in self.stack.chains.tables[chain_key]["assets"]]
        self.checks.require(
            sorted(fork_rates) == sorted(fork_asset_symbols), message=f"GET /rates listed {sorted(fork_rates)}"
        )
        self.checks.require(
            fork_rates["USDC"]["usd"] == "1",
            message=f"USDC at {fork_rates['USDC']['usd']} USD, expected exactly 1 (the peg)",
        )
        for symbol, rate in fork_rates.items():
            self.checks.require(
                rate["usd"] is not None and Decimal(rate["usd"]) > 0 and Decimal(rate["eur"]) > 0,
                message=f"{symbol}: usd {rate['usd']} eur {rate['eur']}",
            )
        return reply.json()

    async def create_paid_invoice(self, order_id: str, *, bearer_headers: dict[str, str]) -> dict[str, object]:
        """A 5 USD invoice made by the account's token and paid in USDC on the fork, once it is swept."""
        chain = self.stack.chain
        create_reply = await self.stack.http_client.post(
            f"{self.stack.api.url}/invoices",
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {chain.network.chain_key: ["USDC"]},
                "order_id": order_id,
                "note": "Premium plan, 1 month",
                "metadata": {"customer_id": 77},
            },
            headers=bearer_headers,
        )
        self.checks.require(
            create_reply.status_code == 201, message=f"create: {create_reply.status_code} {create_reply.text[:200]}"
        )
        invoice = create_reply.json()
        # 5 USDC for the invoice, 5 for the docs' customer address.
        await chain.fund_with_usdc(self.payer.address, base_units=10 * chain.network.usdc_base_units)
        amount_base_units = chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        await chain.wait_for_receipt(
            await chain.send_transaction(
                sender=self.payer.address,
                to=chain.network.usdc_address,
                data=chain.build_erc20_transfer_data(str(invoice["deposit_address"]), base_units=amount_base_units),
            )
        )
        return await self.wait_for_token_invoice(str(invoice["id"]), bearer_headers=bearer_headers)

    async def wait_for_token_invoice(self, invoice_id: str, *, bearer_headers: dict[str, str]) -> dict[str, object]:
        """Paid, and its sweep final, read with the account's own token."""
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            reply = await self.stack.http_client.get(
                f"{self.stack.api.url}/invoices/{invoice_id}", headers=bearer_headers
            )
            invoice = reply.json()
            sweeps = self.documents.read_objects(invoice, "sweeps") if invoice.get("sweeps") else []
            if invoice.get("status") == "paid" and sweeps and sweeps[-1]["status"] == "final":
                return invoice
            self.checks.require(
                time.monotonic() < deadline, message=f"{invoice_id}: not paid and swept in {SCENARIO_TIMEOUT_SECONDS} s"
            )
            await asyncio.sleep(1)
