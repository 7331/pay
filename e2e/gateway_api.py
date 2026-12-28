"""The gateway's API, as the stack's own account and as a payer without one."""

import asyncio
from collections.abc import Awaitable, Callable
import time

from flow_checks import FlowChecks
from flow_command import FlowLog
from fork_chains import ForkChain
import httpx

SCENARIO_TIMEOUT_SECONDS = 180


class GatewayAPI:
    """Invoices and lists of the e2e stack's API. ``account_headers`` sign requests in as the stack's account
    (AccountPasskeySession.build_request_headers) once it has signed up."""

    def __init__(
        self,
        url: str,
        *,
        network: ForkChain,
        http_client: httpx.AsyncClient,
        forget_rate_limit_budgets: Callable[[], Awaitable[None]],
        log: FlowLog,
    ) -> None:
        self.url = url
        self.network = network
        self.http_client = http_client
        self.forget_rate_limit_budgets = forget_rate_limit_budgets
        self.log = log
        self.checks = FlowChecks()
        self.account_headers: dict[str, str] = {}

    async def create_invoice(
        self, *, amount: str, currency: str, asset_symbols: list[str], **fields: object
    ) -> dict[str, object]:
        """The account's invoice on the fork's chain; the destination is the account's payout address (the operator's)
        unless given. ``fields`` are the request's other fields by their own names."""
        reply = await self.http_client.post(
            f"{self.url}/invoices",
            json={
                "price": {"amount": amount, "currency": currency},
                "accepted_assets": {self.network.chain_key: asset_symbols},
                **fields,
            },
            headers=self.account_headers,
        )
        if reply.status_code != 201:
            raise AssertionError(f"create invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def create_native_invoice(self, *, amount: str, **fields: object) -> dict[str, object]:
        """``create_invoice`` priced and paid in the fork's native coin."""
        native_symbol = self.network.native_symbol
        return await self.create_invoice(amount=amount, currency=native_symbol, asset_symbols=[native_symbol], **fields)

    async def read_payment_link(self, payment_link_id: str) -> dict[str, object]:
        """The account's view of its quantity link."""
        reply = await self.http_client.get(f"{self.url}/payment-links/{payment_link_id}", headers=self.account_headers)
        self.checks.require(
            reply.status_code == 200, message=f"read {payment_link_id}: {reply.status_code} {reply.text}"
        )
        return reply.json()

    async def read_list_pages(
        self, path: str, *, headers: dict[str, str], limit: int, page_count: int
    ) -> list[dict[str, object]]:
        """The first ``page_count`` pages of a list, each asked with the ``next_cursor`` of the page before it: every
        page but a list's last is full and names the next one, and no item comes twice. Returns the items in the order
        read."""
        items: list[dict[str, object]] = []
        cursor: str | None = None
        for page_number in range(1, page_count + 1):
            query: dict[str, str | int] = {"limit": limit} if cursor is None else {"limit": limit, "cursor": cursor}
            reply = await self.http_client.get(f"{self.url}{path}", params=query, headers=headers)
            self.checks.require(
                reply.status_code == 200, message=f"{path} page {page_number}: {reply.status_code} {reply.text[:200]}"
            )
            page = reply.json()
            self.checks.require(set(page) == {"items", "next_cursor"}, message=f"{path} answers {sorted(page)}")
            items += page["items"]
            if (cursor := page["next_cursor"]) is None:
                break
            self.checks.require(
                len(page["items"]) == limit,
                message=f"{path} page {page_number} holds {len(page['items'])} of {limit} items",
            )
        item_ids = [str(item["id"]) for item in items]
        self.checks.require(
            len(set(item_ids)) == len(item_ids), message=f"{path} lists an item on two pages: {item_ids}"
        )
        return items

    async def read_invoice(self, invoice_id: str, *, headers: dict[str, str] | None = None) -> dict[str, object]:
        """As the stack's own account, or as the one whose ``headers`` are given."""
        reply = await self.http_client.get(
            f"{self.url}/invoices/{invoice_id}", headers=self.account_headers if headers is None else headers
        )
        self.checks.require(reply.status_code == 200, message=f"read {invoice_id}: {reply.status_code} {reply.text}")
        return reply.json()

    async def read_public_invoice(self, invoice_id: str) -> dict[str, object]:
        """The payer's view, which needs no account."""
        reply = await self.http_client.get(f"{self.url}/public/invoices/{invoice_id}")
        reply.raise_for_status()
        return reply.json()

    async def wait_for_invoice(
        self,
        invoice_id: str,
        *,
        description: str,
        condition: Callable[[dict[str, object]], bool],
        timeout_seconds: float = SCENARIO_TIMEOUT_SECONDS,
        signed_out: bool = False,
        headers: dict[str, str] | None = None,
    ) -> dict[str, object]:
        """The invoice once ``condition`` holds: the payer's view when ``signed_out``, else what ``read_invoice``
        answers with ``headers``."""
        deadline = time.monotonic() + timeout_seconds
        while not condition(
            invoice := await (
                self.read_public_invoice(invoice_id) if signed_out else self.read_invoice(invoice_id, headers=headers)
            )
        ):
            if time.monotonic() > deadline:
                self.log.write("timeout", invoice_id=invoice_id, waiting_for=description, invoice=invoice)
                raise AssertionError(f"{invoice_id}: no {description} in {timeout_seconds} s")
            await asyncio.sleep(1)
        return invoice

    def is_last_sweep_final(self, invoice: dict[str, object]) -> bool:
        match invoice["sweeps"]:
            case [*_, {"status": "final"}]:
                return True
        return False

    def is_paid_and_swept(self, invoice: dict[str, object]) -> bool:
        return invoice["status"] == "paid" and self.is_last_sweep_final(invoice)

    def is_last_refund_final(self, invoice: dict[str, object]) -> bool:
        match invoice["refunds"]:
            case [*_, {"status": "final"}]:
                return True
        return False

    async def send_respecting_rate_limit(
        self, url: str, *, method: str, headers: dict[str, str] | None = None, json: object = None
    ) -> httpx.Response:
        """The answer to a request. Public writes are 10 a minute per network: a 429 is sent again on a full budget."""
        if (reply := await self.http_client.request(method, url, headers=headers, json=json)).status_code != 429:
            return reply
        self.checks.require("retry-after" in reply.headers, message=f"{method} {url}: a 429 without Retry-After")
        self.log.write("rate_limited", url=url, retry_after_seconds=reply.headers["retry-after"])
        await self.forget_rate_limit_budgets()
        return await self.http_client.request(method, url, headers=headers, json=json)

    async def post_at_once(self, requests: list[tuple[str, dict[str, object]]]) -> list[httpx.Response]:
        """Each request (its URL and JSON body) on its own connection, released together by a barrier; the replies in
        the order given."""
        start_barrier = asyncio.Barrier(len(requests))
        async with asyncio.TaskGroup() as payers:
            replies = [
                payers.create_task(self.post_from_own_connection(url, body=body, start_barrier=start_barrier))
                for url, body in requests
            ]
        return [reply.result() for reply in replies]

    async def post_from_own_connection(
        self, url: str, *, body: dict[str, object], start_barrier: asyncio.Barrier
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=60) as payer_client:
            await start_barrier.wait()
            return await payer_client.post(url, json=body)
