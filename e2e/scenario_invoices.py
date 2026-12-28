"""What the browser flow's scenarios do with invoices over the API, beside the pages."""

import asyncio
from datetime import datetime

from fork_stack import ForkStack
from json_documents import JSONDocuments


class ScenarioInvoices:
    """Makes invoices within the write budget and waits for what the gateway does with one by itself."""

    def __init__(self, stack: ForkStack) -> None:
        self.api = stack.api
        self.database = stack.database
        self.documents = JSONDocuments()

    async def create_within_write_budget(
        self, *, amount: str, currency: str, asset_symbols: list[str], **fields: object
    ) -> dict[str, object]:
        """``create_invoice``, waiting out the API's 10 writes a minute per IP (GCRA: one more every 6 s), which the
        scenario before and this one's own page checks spend."""
        for _ in range(15):
            try:
                return await self.api.create_invoice(
                    amount=amount, currency=currency, asset_symbols=asset_symbols, **fields
                )
            except AssertionError as error:
                if "rate_limited" not in str(error):
                    raise
                await asyncio.sleep(6)
        return await self.api.create_invoice(amount=amount, currency=currency, asset_symbols=asset_symbols, **fields)

    def measure_lifetime_seconds(self, invoice: dict[str, object]) -> float:
        created_at = datetime.fromisoformat(str(invoice["created_at"]))
        return (datetime.fromisoformat(str(invoice["expires_at"])) - created_at).total_seconds()

    async def wait_for_paid_and_swept(
        self, invoice_id: str, *, expected_event_types: set[str]
    ) -> tuple[dict[str, object], list[str]]:
        """The invoice once its last sweep is final, and the types of its events once the expected ones are recorded."""
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types=expected_event_types
        )
        return invoice, account_event_types

    async def wait_for_final_stray_payments(self, invoice_id: str, *, description: str) -> dict[str, object]:
        """The invoice once it holds wrong-coin money and all of it is final."""
        return await self.api.wait_for_invoice(
            invoice_id,
            description=description,
            condition=lambda current: (
                bool(current["stray_payments"])
                and all(stray["is_final"] for stray in self.documents.read_objects(current, "stray_payments"))
            ),
        )

    async def wait_for_final_stray_refund(
        self, invoice_id: str, *, asset_symbol: str, description: str
    ) -> dict[str, object]:
        """The invoice once a refund of the wrong coin is final."""
        return await self.api.wait_for_invoice(
            invoice_id,
            description=description,
            condition=lambda current: self.find_final_refund(current, asset_symbol=asset_symbol) is not None,
        )

    def find_final_refund(self, invoice: dict[str, object], *, asset_symbol: str) -> dict[str, object] | None:
        return next(
            (refund for refund in self.list_refunds(invoice, asset_symbol=asset_symbol) if refund["status"] == "final"),
            None,
        )

    def list_refunds(self, invoice: dict[str, object], *, asset_symbol: str) -> list[dict[str, object]]:
        refunds = self.documents.read_objects(invoice, "refunds")
        return [refund for refund in refunds if refund["asset_symbol"] == asset_symbol]

    def has_final_sweep(self, invoice: dict[str, object], *, asset_symbol: str) -> bool:
        return any(
            sweep["status"] == "final" and sweep["asset_symbol"] == asset_symbol
            for sweep in self.documents.read_objects(invoice, "sweeps")
        )
