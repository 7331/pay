"""The Python SDK's ``AsyncPayClient`` on a real account, for python_sdk_flow.py."""

import asyncio
import time

from flow_checks import FlowChecks
from gateway_api import SCENARIO_TIMEOUT_SECONDS
import httpx
from pay_7331.async_client import AsyncPayClient
from pay_7331.invoices.invoice_checker import InvoiceChecker
from pay_7331.models import Invoice


class AsyncSDKClientChecks:
    """Reads one account through the async client."""

    def __init__(self, async_client: AsyncPayClient) -> None:
        self.async_client = async_client
        self.checks = FlowChecks()

    async def wait_until_paid_and_swept(self, invoice_id: str) -> Invoice:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            invoice = await self.async_client.invoices.get(invoice_id)
            if InvoiceChecker().is_paid(invoice) and invoice.sweeps and invoice.sweeps[-1].status == "final":
                return invoice
            self.checks.require(
                time.monotonic() < deadline, message=f"{invoice_id}: not paid and swept in {SCENARIO_TIMEOUT_SECONDS} s"
            )
            await asyncio.sleep(1)

    async def check_order_lookups(self, invoice_id: str, *, order_id: str, order_id_prefix: str) -> None:
        found_invoice = await self.async_client.invoices.find_by_order_id(order_id)
        self.checks.require(
            found_invoice is not None and found_invoice.id == invoice_id,
            message="async order lookup missed the invoice",
        )
        prefixed_ids = [
            invoice.id async for invoice in self.async_client.invoices.iterate(order_id_prefix=order_id_prefix)
        ]
        self.checks.require(prefixed_ids == [invoice_id], message=f"async prefix iteration gave {prefixed_ids}")

    async def export_csv(self) -> bytes:
        return b"".join([chunk async for chunk in self.async_client.invoices.export_csv()])

    async def check_paid_event(self, invoice_id: str) -> None:
        event_types_by_invoice: dict[str | None, set[str]] = {}
        async for event in self.async_client.events.iterate(page_size=10):
            event_types_by_invoice.setdefault(event.invoice_id, set()).add(event.type)
        self.checks.require(
            "invoice.paid" in event_types_by_invoice.get(invoice_id, set()),
            message=f"async events {event_types_by_invoice}",
        )

    async def check_unknown_invoice(self, unknown_invoice_id: str) -> None:
        try:
            await self.async_client.invoices.get(unknown_invoice_id)
        except httpx.HTTPStatusError as error:
            self.checks.require(
                error.response.status_code == 404 and error.response.json()["detail"] == "invoice_not_found",
                message=f"async 404 as {error.response.text}",
            )
        else:
            raise AssertionError("async read of an unknown invoice did not raise HTTPStatusError")
