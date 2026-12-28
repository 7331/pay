"""The CSV export of an account's invoices, for merchant_operations_scenarios.py."""

import csv
from datetime import UTC, datetime, timedelta
import io
import re

from fork_stack import ForkStack
from json_documents import JsonDocuments

INVOICE_EXPORT_COLUMNS = [
    "row_kind", "occurred_at", "invoice_id", "invoice_created_at", "order_id", "invoice_status",
    "is_partial_payment_accepted", "has_late_payment", "note", "price_currency", "price_amount", "chain_id",
    "asset_symbol", "amount_due", "amount_received", "destination_address", "deposit_address", "paid_at",
    "payment_link_id", "row_status", "row_asset_symbol", "row_amount", "asset_price_usd",
    "transaction_hash", "block_number",
    "from_address", "to_address",
]  # fmt: skip
# A spreadsheet would run it (a full-width = up front, a plain one after a ';' separator): the export writes a ' before
# each (OWASP CSV injection).
FORMULA_NOTE = "\uff1d1+1 e2e;=2+2"
NEUTRALIZED_FORMULA_NOTE = "'\uff1d1+1 e2e;'=2+2"


class InvoiceExportCheck:
    """``GET /invoices/export.csv`` of an account with one paid USDC invoice and one whose note is ``FORMULA_NOTE``."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JsonDocuments()
        self.bearer_headers = bearer_headers
        self.url = f"{stack.api.url}/invoices/export.csv"

    async def check(
        self, paid_invoice: dict[str, object], *, session_headers: dict[str, str], payer_address: str
    ) -> str:
        """The CSV by token and by session, its header and the paid invoice's rows; returns the token's CSV."""
        csv_text = await self.read_csv_by_token_and_session(session_headers)
        header, rows = self.read_rows(csv_text)
        self.checks.require(header == INVOICE_EXPORT_COLUMNS, message=f"CSV header {header}")
        self.check_paid_invoice_rows(rows, invoice=paid_invoice, payer_address=payer_address)
        self.check_formula_invoice_row(rows, paid_invoice_id=str(paid_invoice["id"]))
        await self.check_empty_window()
        return csv_text

    async def read_csv_by_token_and_session(self, session_headers: dict[str, str]) -> str:
        token_reply = await self.stack.http_client.get(self.url, headers=self.bearer_headers)
        self.checks.require(
            token_reply.status_code == 200,
            message=f"export by token: {token_reply.status_code} {token_reply.text[:200]}",
        )
        self.checks.require(
            token_reply.headers.get("content-type", "").startswith("text/csv"),
            message=f"export content-type {token_reply.headers.get('content-type')}",
        )
        self.checks.require(
            "attachment" in token_reply.headers.get("content-disposition", ""), message="export is not an attachment"
        )
        session_reply = await self.stack.http_client.get(self.url, headers=session_headers)
        self.checks.require(session_reply.status_code == 200, message=f"export by session: {session_reply.status_code}")
        self.checks.require(
            session_reply.text == token_reply.text, message="the session's CSV differs from the token's"
        )
        return token_reply.text

    def read_rows(self, csv_text: str) -> tuple[list[str], list[dict[str, str]]]:
        reader = csv.DictReader(io.StringIO(csv_text, newline=""))
        return list(reader.fieldnames or []), list(reader)

    def check_paid_invoice_rows(
        self, rows: list[dict[str, str]], *, invoice: dict[str, object], payer_address: str
    ) -> None:
        rows_by_kind: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            if row["invoice_id"] == invoice["id"]:
                rows_by_kind.setdefault(row["row_kind"], []).append(row)
        self.checks.require(
            sorted(rows_by_kind) == ["invoice", "payment", "sweep"], message=f"row kinds {sorted(rows_by_kind)}"
        )
        invoice_row = rows_by_kind["invoice"][0]
        self.checks.require(
            invoice_row["invoice_status"] == "paid"
            and invoice_row["amount_due"] == invoice["amount_due"]
            and invoice_row["amount_received"] == invoice["amount_received"]
            and invoice_row["price_amount"] == "5.00"
            and invoice_row["price_currency"] == "USD"
            and invoice_row["chain_id"] == self.stack.chain.network.chain_key
            and invoice_row["asset_symbol"] == "USDC"
            and invoice_row["order_id"] == invoice["order_id"]
            and invoice_row["note"] == invoice["note"]
            and invoice_row["paid_at"].endswith("Z")
            and invoice_row["occurred_at"] == invoice_row["invoice_created_at"],
            message=f"invoice row {invoice_row}",
        )
        payment_row = rows_by_kind["payment"][0]
        payment = self.documents.read_object(invoice, "payments", 0)
        self.checks.require(
            payment_row["row_status"] == "final"
            and payment_row["row_asset_symbol"] == "USDC"
            and payment_row["row_amount"] == invoice["amount_due"]
            and payment_row["from_address"] == payer_address
            and payment_row["to_address"] == invoice["deposit_address"]
            and payment_row["transaction_hash"] == payment["transaction_hash"]
            and payment_row["block_number"] == str(payment["block_number"])
            and payment_row["asset_price_usd"] in {"1", ""}
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", payment_row["occurred_at"]) is not None,
            message=f"payment row {payment_row}",
        )
        sweep_row = rows_by_kind["sweep"][0]
        self.checks.require(
            sweep_row["row_status"] == "final"
            and sweep_row["row_amount"] == invoice["amount_due"]
            and sweep_row["to_address"] == invoice["destination_address"]
            and sweep_row["from_address"] == invoice["deposit_address"],
            message=f"sweep row {sweep_row}",
        )

    def check_formula_invoice_row(self, rows: list[dict[str, str]], *, paid_invoice_id: str) -> None:
        other_invoice_rows = [
            row for row in rows if row["row_kind"] == "invoice" and row["invoice_id"] != paid_invoice_id
        ]
        formula_notes = [row["note"] for row in other_invoice_rows]
        self.checks.require(
            formula_notes == [NEUTRALIZED_FORMULA_NOTE], message=f"formula note exported as {formula_notes}"
        )
        # Its payer has picked no coin yet: the price is known, the network and the coin are blank.
        self.checks.require(
            other_invoice_rows[0]["price_amount"] == "1.00"
            and other_invoice_rows[0]["chain_id"] == ""
            and other_invoice_rows[0]["asset_symbol"] == "",
            message=f"unpicked invoice row {other_invoice_rows[0]}",
        )

    async def check_empty_window(self) -> None:
        """Invoices made from tomorrow on: the header alone."""
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        empty_reply = await self.stack.http_client.get(
            self.url, params={"created_from": future}, headers=self.bearer_headers
        )
        self.checks.require(
            empty_reply.status_code == 200 and self.read_rows(empty_reply.text)[1] == [],
            message=f"export from tomorrow: {empty_reply.status_code} {empty_reply.text[:200]}",
        )
