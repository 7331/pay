"""The developer docs' example requests on an account's invoices and links, for merchant_operations_scenarios.py."""

from fork_stack import ForkStack
import httpx

# The docs show the first events of the token's event page, as they show the first CSV rows.
DOCUMENTED_EVENT_COUNT = 2


class MerchantDocsRequests:
    """Sends the documented requests the scenario has not made yet, as the docs' examples send them, with an account's
    token, and keeps the answers."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.http_client = stack.http_client
        self.bearer_headers = bearer_headers
        self.url = stack.api.url
        self.chain_key = stack.chain.network.chain_key

    async def capture_invoice_requests(self, paid_invoice: dict[str, object]) -> dict[str, object]:
        """A minimal invoice, its coin picked, the paid order found again and the networks."""
        minimal_reply = await self.post_five_dollar_invoice()
        self.checks.require(
            minimal_reply.status_code == 201,
            message=f"docs create: {minimal_reply.status_code} {minimal_reply.text[:200]}",
        )
        minimal_invoice = minimal_reply.json()
        self.checks.require(
            minimal_invoice["status"] == "awaiting_asset" or minimal_invoice["asset"] is not None,
            message=f"docs create status {minimal_invoice['status']}",
        )
        self.checks.require(
            (minimal_invoice["chain"] is None) == (minimal_invoice["asset"] is None),
            message=f"docs create names {minimal_invoice['chain']} with coin {minimal_invoice['asset']}",
        )
        chosen_reply = await self.stack.api.send_respecting_rate_limit(
            f"{self.url}/public/invoices/{minimal_invoice['id']}/payment-option",
            method="POST",
            json={"chain_id": self.chain_key, "asset_symbol": "USDC"},
        )
        self.checks.require(
            chosen_reply.status_code == 200,
            message=f"docs choose option: {chosen_reply.status_code} {chosen_reply.text[:200]}",
        )
        order_reply = await self.http_client.get(
            f"{self.url}/invoices", params={"order_id": str(paid_invoice["order_id"])}, headers=self.bearer_headers
        )
        prefix_reply = await self.http_client.get(
            f"{self.url}/invoices",
            params={"order_id_prefix": "customer-77:", "status": "paid"},
            headers=self.bearer_headers,
        )
        self.checks.require(
            [item["id"] for item in prefix_reply.json()["items"]] == [paid_invoice["id"]],
            message=f"order_id_prefix found {[item['id'] for item in prefix_reply.json()['items']]}",
        )
        return {
            "create_invoice": minimal_invoice,
            "choose_payment_option": chosen_reply.json(),
            "find_order": order_reply.json(),
            "list_customer_invoices": prefix_reply.json(),
            "list_chains": (await self.http_client.get(f"{self.url}/chains")).json(),
        }

    async def capture_merchant_route_requests(self, *, expired_order_id: str, shop_order_id: str) -> dict[str, object]:
        """The token's merchant routes (2026-10-21) as the docs' examples send them: cancel, replace an expired order,
        shop links with a per-invoice callback, the event list and a quantity link made and closed."""
        return {
            "cancel_invoice": await self.cancel_invoice(),
            "replace_expired_order": await self.replace_expired_order(expired_order_id),
            "shop_links_and_callback": await self.create_shop_invoice(shop_order_id),
            "list_invoice_events": await self.read_event_page(),
            **await self.create_and_close_payment_link(),
        }

    async def post_five_dollar_invoice(self, **fields: object) -> httpx.Response:
        """The answer to a new 5 USD invoice. ``fields`` are the request's other fields by their own names."""
        return await self.http_client.post(
            f"{self.url}/invoices",
            json={"price": {"amount": "5", "currency": "USD"}, **fields},
            headers=self.bearer_headers,
        )

    async def cancel_invoice(self) -> dict[str, object]:
        cancel_reply = await self.post_five_dollar_invoice()
        self.checks.require(
            cancel_reply.status_code == 201,
            message=f"docs cancel create: {cancel_reply.status_code} {cancel_reply.text[:200]}",
        )
        cancelled_reply = await self.http_client.post(
            f"{self.url}/invoices/{cancel_reply.json()['id']}/cancel", headers=self.bearer_headers
        )
        self.checks.require(
            cancelled_reply.status_code == 200 and cancelled_reply.json()["status"] == "cancelled",
            message=f"docs cancel: {cancelled_reply.status_code} {cancelled_reply.text[:200]}",
        )
        return cancelled_reply.json()

    async def replace_expired_order(self, order_id: str) -> dict[str, object]:
        expired_reply = await self.post_five_dollar_invoice(order_id=order_id)
        self.checks.require(
            expired_reply.status_code == 201, message=f"docs expired order create: {expired_reply.status_code}"
        )
        expired_invoice_id = str(expired_reply.json()["id"])
        await self.stack.database.expire_invoice_now(expired_invoice_id, signed_out=True)
        replacing_reply = await self.post_five_dollar_invoice(order_id=order_id, replace_expired=True)
        self.checks.require(
            replacing_reply.status_code == 201 and replacing_reply.json()["replaces_invoice_id"] == expired_invoice_id,
            message=f"docs replace: {replacing_reply.status_code} {replacing_reply.text[:200]}",
        )
        return replacing_reply.json()

    async def create_shop_invoice(self, order_id: str) -> dict[str, object]:
        callback_url = "https://shop.example/pay-events"
        shop_reply = await self.post_five_dollar_invoice(
            order_id=order_id,
            return_url="https://shop.example/cart",
            success_url="https://shop.example/thanks",
            callback_url=callback_url,
        )
        self.checks.require(
            shop_reply.status_code == 201 and shop_reply.json()["callback_url"] == callback_url,
            message=f"docs shop links: {shop_reply.status_code} {shop_reply.text[:200]}",
        )
        return shop_reply.json()

    async def read_event_page(self) -> dict[str, object]:
        """The first documented events. The event list and the invoice list are also read two items at a time."""
        events_reply = await self.http_client.get(
            f"{self.url}/events", params={"limit": "50"}, headers=self.bearer_headers
        )
        self.checks.require(
            events_reply.status_code == 200,
            message=f"docs events: {events_reply.status_code} {events_reply.text[:200]}",
        )
        event_page = events_reply.json()
        invoices_reply = await self.http_client.get(f"{self.url}/invoices", headers=self.bearer_headers)
        for path, first_items in (("/events", event_page["items"]), ("/invoices", invoices_reply.json()["items"])):
            paged_items = await self.stack.api.read_list_pages(path, headers=self.bearer_headers, limit=2, page_count=2)
            self.checks.require(
                [item["id"] for item in paged_items] == [item["id"] for item in first_items[:4]]
                and len(paged_items) == 4,
                message=f"{path} two at a time: {[item['id'] for item in paged_items]}",
            )
        return {**event_page, "items": event_page["items"][:DOCUMENTED_EVENT_COUNT]}

    async def create_and_close_payment_link(self) -> dict[str, object]:
        link_reply = await self.http_client.post(
            f"{self.url}/payment-links",
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {self.chain_key: ["USDC", "POL"]},
                "quantity": 10,
            },
            headers=self.bearer_headers,
        )
        self.checks.require(
            link_reply.status_code == 201, message=f"docs link create: {link_reply.status_code} {link_reply.text[:200]}"
        )
        closed_link_reply = await self.http_client.post(
            f"{self.url}/payment-links/{link_reply.json()['id']}/close", headers=self.bearer_headers
        )
        self.checks.require(
            closed_link_reply.status_code == 200, message=f"docs link close: {closed_link_reply.status_code}"
        )
        return {"create_payment_link": link_reply.json(), "close_payment_link": closed_link_reply.json()}
