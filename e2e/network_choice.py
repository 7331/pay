"""The payer's choice of coin and network, as the gateway's API and database have it."""

from decimal import Decimal
import re

from fork_chains import ForkChain
from fork_stack import ForkStack
import httpx
from json_documents import JsonDocuments


class NetworkChoice:
    """Makes invoices that offer both networks, reads what they offer and picks one."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.api = stack.api
        self.database = stack.database
        self.documents = JsonDocuments()

    def list_offered_pairs(self, invoice_or_link: dict[str, object]) -> list[tuple[str, str]]:
        """(chain key, coin symbol) of every payment option, in the order the API gave them."""
        return [
            (
                str(self.documents.read_value(option, "chain", "id")),
                str(self.documents.read_value(option, "asset", "symbol")),
            )
            for option in self.read_payment_options(invoice_or_link)
        ]

    def read_option_amount(self, invoice_or_link: dict[str, object], *, chain: ForkChain, asset_symbol: str) -> Decimal:
        for option in self.documents.read_objects(invoice_or_link, "payment_options"):
            if (
                self.documents.read_value(option, "chain", "id") == chain.chain_key
                and self.documents.read_value(option, "asset", "symbol") == asset_symbol
            ):
                self.checks.require(
                    option["amount"] is not None, message=f"{asset_symbol} on {chain.chain_key} has no amount"
                )
                return Decimal(str(option["amount"]))
        raise AssertionError(f"no option {asset_symbol} on {chain.chain_key}")

    def read_payment_options(self, invoice_or_link: dict[str, object]) -> list[dict[str, object]]:
        match invoice_or_link["payment_options"]:
            case list() as options:
                return self.documents.read_objects(options)
            case options:
                raise AssertionError(f"payment_options is {options!r}")

    async def create_public_invoice(
        self, *, destination: str, accepted_assets: dict[str, list[str]], price_amount: str = "5", note: str = ""
    ) -> dict[str, object]:
        """What `/` posts signed out: a USD amount on both networks with the maker's exact coins on each."""
        reply = await self.stack.http_client.post(
            f"{self.api.url}/public/invoices",
            json={
                "price": {"amount": price_amount, "currency": "USD"},
                "destination_address": destination,
                "note": note,
                "accepted_assets": accepted_assets,
            },
        )
        self.checks.require(reply.status_code == 201, message=f"public invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def check_nothing_to_pay_to_before_the_pick(self, invoice: dict[str, object]) -> None:
        """No network, address, payment URI or QR until the payer's one tap names the coin and the network."""
        invoice_id = str(invoice["id"])
        self.checks.require(invoice["status"] == "awaiting_asset", message=f"new invoice status {invoice['status']}")
        self.checks.require(
            invoice["deposit_address"] is None and invoice["payment_uri"] is None,
            message="an address shows before the pick",
        )
        self.checks.require(invoice["asset"] is None, message=f"an asset shows before the pick: {invoice['asset']}")
        self.checks.require(invoice["chain"] is None, message=f"a network shows before the pick: {invoice['chain']}")
        self.checks.require(bool(invoice["payment_options"]), message="no payment option is offered before the pick")
        row = await self.read_invoice_row(invoice_id)
        self.checks.require(
            row["deposit_address"] == "",
            message=f"the database holds a deposit {row['deposit_address']} before the pick",
        )
        qr_reply = await self.stack.http_client.get(f"{self.api.url}/public/invoices/{invoice_id}/qr.svg")
        self.checks.require(
            qr_reply.status_code == 409, message=f"a QR before the pick answered {qr_reply.status_code}"
        )

    async def read_invoice_row(self, invoice_id: str) -> dict[str, str]:
        if not re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id):
            raise AssertionError(f"not an invoice id: {invoice_id!r}")
        row = await self.database.run_sql(
            f"SELECT chain_key, coalesce(asset_symbol, ''), coalesce(deposit_address, ''), status FROM invoices WHERE id = '{invoice_id}'",  # noqa: S608
        )
        chain_key, asset_symbol, deposit_address, status = row.split("|")
        return {
            "chain_key": chain_key,
            "asset_symbol": asset_symbol,
            "deposit_address": deposit_address,
            "status": status,
        }

    async def pick_pair(self, invoice_id: str, *, chain: ForkChain, asset_symbol: str = "USDC") -> httpx.Response:
        return await self.stack.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/payment-option",
            json={"asset_symbol": asset_symbol, "chain_id": chain.chain_key},
        )
