"""Real Arbitrum One pay-through, invoked by hand through run_arbitrum_live_flow.sh.

Pays native ETH, USDT0 through a quantity link, and a USDC overpayment whose excess is refunded; without the operator
account's API token (PAY_LIVE_OPERATOR_API_TOKEN) the overpayment is skipped and the run says so. No key, cookie, token
or request body is logged.
"""

import argparse
import asyncio
from decimal import Decimal
import sys
import time

from eth_abi import encode
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak
import httpx2
from live.live_flow import ArbitrumLiveSettings, LiveDatabase, LiveFlowLog, has_secret_value, scrub_request_headers
from stack.flow_checks import require
import uvloop


class ArbitrumLiveChain:
    """Reads, and sends a signed transaction until it is mined. The caller picks the nonce: the payer's from the chain
    (``send_from_payer``), the operator's from the gateway's allocator (``ArbitrumLiveOperator``)."""

    def __init__(
        self,
        http_client: httpx2.AsyncClient,
        *,
        # chains.toml key: the operator_nonces and outgoing_operations rows and the invoices' network.
        chain_key: str = "arbitrum",
        chain_id: int = 42161,
        rpc_urls: tuple[str, ...] = (
            "https://arb1.arbitrum.io/rpc",
            "https://arbitrum-one-rpc.publicnode.com",
            "https://arbitrum.drpc.org",
        ),
    ) -> None:
        self.http_client = http_client
        self.chain_key = chain_key
        self.chain_id = chain_id
        self.rpc_urls = rpc_urls
        self.token_addresses = {
            "USDC": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
            "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
        }

    async def call_rpc(self, method: str, *params: object) -> object:
        for rpc_url in self.rpc_urls:
            try:
                response = await self.http_client.post(
                    rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
                )
                response.raise_for_status()
                result = response.json()
                if "result" in result:
                    return result["result"]
            except httpx2.HTTPError, ValueError:
                continue
        raise RuntimeError(f"Arbitrum RPC did not answer {method}")

    async def read_quantity(self, method: str, *params: object) -> int:
        return int(str(await self.call_rpc(method, *params)), 16)

    async def is_expected_chain(self) -> bool:
        return await self.read_quantity("eth_chainId") == self.chain_id

    async def read_native_balance(self, address: str) -> int:
        return await self.read_quantity("eth_getBalance", address, "latest")

    async def read_token_balance(self, address: str, *, symbol: str) -> int:
        call_data = "0x" + (bytes.fromhex("70a08231") + encode(["address"], [address])).hex()
        return await self.read_quantity("eth_call", {"to": self.token_addresses[symbol], "data": call_data}, "latest")

    def build_token_transfer(self, recipient: str, *, base_units: int) -> bytes:
        return bytes.fromhex("a9059cbb") + encode(["address", "uint256"], [recipient, base_units])

    async def wait_for_mined_receipt(self, transaction_hash: str, *, receipt_timeout_seconds: int = 120) -> None:
        deadline = time.monotonic() + receipt_timeout_seconds
        while time.monotonic() < deadline:
            match await self.call_rpc("eth_getTransactionReceipt", transaction_hash):
                case None:
                    await asyncio.sleep(2)
                case dict() as receipt:
                    require(int(receipt["status"], 16) == 1, message=f"transaction reverted: {transaction_hash}")
                    return
                case answer:
                    raise TypeError(f"{transaction_hash}: the endpoint answered {answer!r}, not a receipt")
        raise RuntimeError(f"transaction was not mined within {receipt_timeout_seconds}s: {transaction_hash}")

    async def prepare_transaction(
        self,
        account: LocalAccount,
        *,
        destination: str,
        amount_wei: int,
        call_data: bytes = b"",
        maximum_transaction_fee_wei: int = 10**15,
    ) -> dict:
        """Everything but the nonce."""
        latest_block = await self.call_rpc("eth_getBlockByNumber", "latest", False)  # noqa: FBT003 (JSON-RPC takes its parameters by position)
        priority_fee = await self.read_quantity("eth_maxPriorityFeePerGas")
        match latest_block:
            case {"baseFeePerGas": base_fee}:
                maximum_fee = 2 * int(str(base_fee), 16) + priority_fee
            case _:
                raise TypeError(f"the endpoint answered {latest_block!r}, not the latest block")
        estimate_fields = {
            "from": account.address,
            "to": destination,
            "value": hex(amount_wei),
            "data": "0x" + call_data.hex(),
        }
        # Nitro's estimate includes the L1 posting component. A fixed 21,000 gas limit is not a native-transfer estimate.
        gas_limit = await self.read_quantity("eth_estimateGas", estimate_fields) * 5 // 4 + 10_000
        require(
            gas_limit * maximum_fee <= maximum_transaction_fee_wei, message="live run fee estimate exceeds its limit"
        )
        return {
            "type": 2,
            "chainId": self.chain_id,
            "to": destination,
            "value": amount_wei,
            "data": call_data,
            "gas": gas_limit,
            "maxFeePerGas": maximum_fee,
            "maxPriorityFeePerGas": priority_fee,
        }

    async def broadcast_until_mined(self, account: LocalAccount, *, transaction: dict) -> str:
        signed = account.sign_transaction(transaction)
        expected_hash = "0x" + signed.hash.hex().removeprefix("0x")
        raw_transaction = "0x" + signed.raw_transaction.hex().removeprefix("0x")
        # Rebroadcast the same signed transaction only; an unclear response never allocates a replacement nonce.
        for rpc_url in self.rpc_urls:
            try:
                response = await self.http_client.post(
                    rpc_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "eth_sendRawTransaction", "params": [raw_transaction]},
                )
                if response.json().get("result") == expected_hash:
                    await self.wait_for_mined_receipt(expected_hash)
                    return expected_hash
            except httpx2.HTTPError, ValueError:
                continue
        await self.wait_for_mined_receipt(expected_hash)
        return expected_hash

    async def read_pending_nonce(self, address: str) -> int:
        return await self.read_quantity("eth_getTransactionCount", address, "pending")

    async def send_from_payer(
        self, payer: LocalAccount, *, destination: str, amount_wei: int, call_data: bytes = b""
    ) -> str:
        transaction = await self.prepare_transaction(
            payer, destination=destination, amount_wei=amount_wei, call_data=call_data
        )
        transaction["nonce"] = await self.read_pending_nonce(payer.address)
        return await self.broadcast_until_mined(payer, transaction=transaction)


class ArbitrumLiveOperator:
    """Allocates each nonce in Postgres before signing, exactly as the watcher does."""

    def __init__(
        self, account: LocalAccount, *, chain: ArbitrumLiveChain, database: LiveDatabase, log: LiveFlowLog
    ) -> None:
        self.account = account
        self.chain = chain
        self.database = database
        self.log = log

    async def send(self, *, destination: str, amount_wei: int, call_data: bytes = b"") -> str:
        transaction = await self.chain.prepare_transaction(
            self.account, destination=destination, amount_wei=amount_wei, call_data=call_data
        )
        rows = await self.database.fetch_rows(
            "UPDATE operator_nonces SET next_nonce = next_nonce + 1 WHERE chain_key = %s AND operator_address = %s "
            "RETURNING next_nonce - 1",
            parameters=(self.chain.chain_key, self.account.address),
        )
        require(len(rows) == 1, message="watcher has not adopted Arbitrum operator nonce")
        transaction["nonce"] = int(rows[0][0])
        # No fallthrough retry at a fresh nonce: on a broadcast outage this exact nonce must be recovered next run.
        return await self.chain.broadcast_until_mined(self.account, transaction=transaction)

    async def recover_unused_nonces(self) -> None:
        latest_nonce = await self.chain.read_quantity("eth_getTransactionCount", self.account.address, "latest")
        pending_nonce = await self.chain.read_pending_nonce(self.account.address)
        rows = await self.database.fetch_rows(
            "SELECT next_nonce FROM operator_nonces WHERE chain_key=%s AND operator_address=%s",
            parameters=(self.chain.chain_key, self.account.address),
        )
        require(len(rows) == 1, message="Arbitrum operator nonce is not initialized")
        allocated_nonce = int(rows[0][0])
        require(latest_nonce <= allocated_nonce, message="operator nonce advanced outside its allocator")
        require(latest_nonce == pending_nonce, message="operator has a pending transaction; finish it before this run")
        for nonce in range(latest_nonce, allocated_nonce):
            assigned = await self.database.fetch_rows(
                "SELECT id FROM outgoing_operations WHERE chain_key=%s AND operator_address=%s AND nonce=%s",
                parameters=(self.chain.chain_key, self.account.address, nonce),
            )
            require(not assigned, message="allocated nonce belongs to a gateway operation, so it is not replaced")
            transaction = await self.chain.prepare_transaction(
                self.account, destination=self.account.address, amount_wei=0
            )
            transaction["nonce"] = nonce
            transaction_hash = await self.chain.broadcast_until_mined(self.account, transaction=transaction)
            self.log.write("unused_operator_nonce_filled", transaction=transaction_hash)

    async def require_idle_with_float(self) -> None:
        """Stops the run while the watcher still sends from this key or the float is too small."""
        active = await self.database.fetch_rows(
            "SELECT count(*) FROM outgoing_operations WHERE chain_key=%s AND operator_address=%s AND status = ANY(%s)",
            parameters=(
                self.chain.chain_key,
                self.account.address,
                ["pending", "waiting_for_float", "broadcast", "mined"],
            ),
        )
        require(active[0][0] == 0, message="operator has active Arbitrum operations")
        require(
            await self.chain.read_native_balance(self.account.address) > 2 * 10**15,
            message="ETH float too small for live run",
        )
        require(
            await self.chain.read_token_balance(self.account.address, symbol="USDC") >= 5_500_000,
            message="USDC float too small for live run",
        )
        require(
            await self.chain.read_token_balance(self.account.address, symbol="USDT") >= 2_000_000,
            message="USDT float too small for live run",
        )


class ArbitrumLiveGateway:
    """Requests as the throwaway account unless told otherwise. An answer is the plain object the API sent."""

    def __init__(self, settings: ArbitrumLiveSettings, *, http_client: httpx2.AsyncClient) -> None:
        self.http_client = http_client
        self.api_url = settings.api_url
        self.account_headers = {
            "Cookie": f"__Host-pay_account_session={settings.account_session_token.get_secret_value()}",
            "Origin": settings.public_base_url.rstrip("/"),
        }
        self.operator_account_headers = (
            {"Authorization": f"Bearer {settings.operator_api_token.get_secret_value()}"}
            if settings.operator_api_token is not None and settings.operator_api_token.get_secret_value()
            else None
        )

    async def send(
        self, method: str, *, url: str, headers: dict[str, str] | None = None, json: object = None
    ) -> httpx2.Response:
        http_request = self.http_client.build_request(method, url, headers=headers, json=json)
        try:
            return await self.http_client.send(http_request)
        finally:
            scrub_request_headers(http_request)

    async def request(
        self,
        method: str,
        *,
        path: str,
        body: dict | None = None,
        expected_status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> dict:
        """A read is asked up to six times while the API is unreachable or answers a 5xx; a write is sent once."""
        attempts_left = 6 if method == "GET" else 1
        while True:
            attempts_left -= 1
            try:
                response = await self.send(
                    method,
                    url=self.api_url + path,
                    headers=self.account_headers if headers is None else headers,
                    json=body,
                )
            except httpx2.TransportError:
                if attempts_left == 0:
                    raise
            else:
                if response.status_code < 500 or attempts_left == 0:
                    require(
                        response.status_code == expected_status,
                        message=f"gateway {method} {path} returned {response.status_code}",
                    )
                    return response.json()
            await asyncio.sleep(2)

    async def read_public_invoice(self, invoice_id: str) -> dict:
        return await self.request("GET", path=f"/public/invoices/{invoice_id}")

    async def create_chosen_invoice(
        self, *, symbol: str, destination: str, note: str, by_operator_account: bool = False
    ) -> dict:
        """A 1 USD invoice on both networks, picked on Arbitrum. ``by_operator_account``: made with the operator
        account's API token (``POST /invoices``) rather than signed out, so the float refunds on it."""
        invoice = await self.request(
            "POST",
            path="/invoices" if by_operator_account else "/public/invoices",
            expected_status=201,
            body={
                "price": {"amount": "1", "currency": "USD"},
                "accepted_assets": {"polygon": ["USDC"] if symbol == "ETH" else [symbol], "arbitrum": [symbol]},
                "destination_address": destination,
                "note": note,
            },
            headers=self.operator_account_headers if by_operator_account else None,
        )
        require(
            invoice["status"] == "awaiting_asset" and invoice["deposit_address"] is None,
            message="mixed invoice exposed a deposit before the network choice",
        )
        require(invoice["chain"] is None, message="mixed invoice names a network before the choice")
        options = invoice["payment_options"]
        require(
            any(option["chain"]["id"] == "arbitrum" and option["asset"]["symbol"] == symbol for option in options),
            message="invoice offers no requested Arbitrum coin",
        )
        return await self.request(
            "POST",
            path=f"/public/invoices/{invoice['id']}/payment-option",
            body={"chain_id": "arbitrum", "asset_symbol": symbol},
        )


class ArbitrumLiveFlow:
    """Three payments on production, or the wait for those of an earlier run. Whatever ends the payments, Ctrl-C
    included, the payer's leftovers go back and then the throwaway account is deleted."""

    def __init__(self, settings: ArbitrumLiveSettings) -> None:
        self.settings = settings
        self.log = LiveFlowLog(shows_time=False)
        operator_account: LocalAccount = Account.from_key(settings.operator_private_key.get_secret_value())
        self.operator_address = operator_account.address
        # Derived from the operator's key, so another run recovers the leftovers after a crash.
        self.payer: LocalAccount = Account.from_key(
            keccak(bytes(operator_account.key) + b"pay-7331 arbitrum live e2e payer")
        )
        self.database = LiveDatabase(settings.database_url.get_secret_value())
        self.http_client = httpx2.AsyncClient(timeout=20, trust_env=False)
        self.chain = ArbitrumLiveChain(self.http_client)
        self.operator = ArbitrumLiveOperator(operator_account, chain=self.chain, database=self.database, log=self.log)
        self.gateway = ArbitrumLiveGateway(settings, http_client=self.http_client)

    async def run(self, *, resumed_invoice_ids: list[str], refund_invoice_id: str | None) -> None:
        try:
            if resumed_invoice_ids:
                await self.resume(resumed_invoice_ids, refund_invoice_id=refund_invoice_id)
            else:
                await self.pay_through()
        finally:
            # Deleting a test account removes its credentials and sessions; invoice rows and chain evidence stay.
            if self.settings.account_username:
                await self.database.fetch_rows(
                    "DELETE FROM accounts WHERE username=%s RETURNING id", parameters=(self.settings.account_username,)
                )
            await self.http_client.aclose()

    async def resume(self, invoice_ids: list[str], *, refund_invoice_id: str | None) -> None:
        require(refund_invoice_id in invoice_ids, message="resume must include the overpaid invoice")
        invoices = [{"id": invoice_id, "expect_refund": invoice_id == refund_invoice_id} for invoice_id in invoice_ids]
        await self.wait_for_paid_and_settled_invoices(invoices)
        await self.verify_final_invoices(invoices)
        await self.return_payer_leftovers()

    async def pay_through(self) -> None:
        require(await self.chain.is_expected_chain(), message="RPC answered the wrong chain")
        await self.operator.recover_unused_nonces()
        await self.operator.require_idle_with_float()
        await self.fund_payer()
        try:
            invoices = [await self.pay_native_invoice(), await self.pay_link_invoice()]
            if has_secret_value(self.settings.operator_api_token):
                invoices.append(await self.overpay_operator_invoice())
            else:
                self.log.write(
                    "overpayment_skipped",
                    reason="PAY_LIVE_OPERATOR_API_TOKEN is not set: only an operator account's invoices get float refunds",
                )
            await self.wait_for_paid_and_settled_invoices(invoices)
            await self.verify_final_invoices(invoices)
        finally:
            await self.return_payer_leftovers()

    async def fund_payer(self) -> None:
        """Gas first, so a crashed run's leftovers can go back before this run's money comes."""
        await self.fund_payer_gas()
        await self.return_payer_leftovers()
        await self.fund_payer_gas()
        for symbol, base_units in [("USDC", 2_500_000), ("USDT", 2_000_000)]:
            transaction_hash = await self.operator.send(
                destination=self.chain.token_addresses[symbol],
                amount_wei=0,
                call_data=self.chain.build_token_transfer(self.payer.address, base_units=base_units),
            )
            self.log.write("payer_token_funded", symbol=symbol, transaction=transaction_hash)

    async def fund_payer_gas(self) -> None:
        transaction_hash = await self.operator.send(destination=self.payer.address, amount_wei=10**15)
        self.log.write("payer_native_funded", transaction=transaction_hash)

    async def pay_native_invoice(self) -> dict:
        invoice = await self.gateway.create_chosen_invoice(
            symbol="ETH", destination=self.operator_address, note="live e2e: Arbitrum native"
        )
        amount_wei = int(Decimal(invoice["amount_due"]).scaleb(18))
        transaction_hash = await self.chain.send_from_payer(
            self.payer, destination=invoice["deposit_address"], amount_wei=amount_wei
        )
        self.log.write("native_payment_sent", invoice=invoice["id"], transaction=transaction_hash)
        return invoice

    async def pay_link_invoice(self) -> dict:
        """USDT0 through a quantity link for one payer, which then takes no second one."""
        link = await self.gateway.request(
            "POST",
            path="/payment-links",
            expected_status=201,
            body={
                "price": {"amount": "1", "currency": "USD"},
                "accepted_assets": {"polygon": ["USDT"], "arbitrum": ["USDT"]},
                "quantity": 1,
                "destination_address": self.operator_address,
                "note": "live e2e: Arbitrum quantity link",
            },
        )
        link_invoices_path = f"/public/payment-links/{link['id']}/invoices"
        invoice = await self.gateway.request(
            "POST",
            path=link_invoices_path,
            expected_status=201,
            body={"chain_id": "arbitrum", "asset_symbol": "USDT"},
        )
        base_units = int(Decimal(invoice["amount_due"]).scaleb(6))
        transaction_hash = await self.send_payer_token(
            "USDT", recipient=invoice["deposit_address"], base_units=base_units
        )
        second_payer_reply = await self.gateway.send(
            "POST",
            url=self.gateway.api_url + link_invoices_path,
            headers=self.gateway.account_headers,
            json={"chain_id": "polygon", "asset_symbol": "USDT"},
        )
        require(second_payer_reply.status_code == 400, message="quantity link allowed a second payer")
        self.log.write("quantity_payment_sent", invoice=invoice["id"], transaction=transaction_hash, sold_out=True)
        return invoice

    async def overpay_operator_invoice(self) -> dict:
        if self.settings.refundable_destination is None:
            raise KeyError("PAY_DEFAULT_DESTINATION_ADDRESS")
        invoice = await self.gateway.create_chosen_invoice(
            symbol="USDC",
            destination=self.settings.refundable_destination,
            note="live e2e: Arbitrum overpay",
            by_operator_account=True,
        )
        transaction_hash = await self.send_payer_token(
            "USDC", recipient=invoice["deposit_address"], base_units=2_500_000
        )
        invoice["expect_refund"] = True
        self.log.write("overpayment_sent", invoice=invoice["id"], transaction=transaction_hash)
        return invoice

    async def send_payer_token(self, symbol: str, *, recipient: str, base_units: int) -> str:
        return await self.chain.send_from_payer(
            self.payer,
            destination=self.chain.token_addresses[symbol],
            amount_wei=0,
            call_data=self.chain.build_token_transfer(recipient, base_units=base_units),
        )

    async def return_payer_leftovers(self) -> None:
        for symbol in self.chain.token_addresses:
            if token_balance := await self.chain.read_token_balance(self.payer.address, symbol=symbol):
                transaction_hash = await self.send_payer_token(
                    symbol, recipient=self.operator_address, base_units=token_balance
                )
                self.log.write(
                    "payer_token_returned", symbol=symbol, base_units=token_balance, transaction=transaction_hash
                )
        if balance := await self.chain.read_native_balance(self.payer.address):
            transaction = await self.chain.prepare_transaction(
                self.payer, destination=self.operator_address, amount_wei=0
            )
            if (remaining := balance - transaction["gas"] * transaction["maxFeePerGas"]) > 0:
                transaction["value"] = remaining
                transaction["nonce"] = await self.chain.read_pending_nonce(self.payer.address)
                transaction_hash = await self.chain.broadcast_until_mined(self.payer, transaction=transaction)
                self.log.write("payer_native_returned", transaction=transaction_hash)

    async def wait_for_paid_and_settled_invoices(self, invoices: list[dict]) -> None:
        deadline = time.monotonic() + 3600
        last_statuses: dict[str, str] = {}
        while time.monotonic() < deadline:
            complete = True
            for invoice in invoices:
                view = await self.gateway.read_public_invoice(invoice["id"])
                status = view["status"]
                if last_statuses.get(invoice["id"]) != status:
                    self.log.write("invoice_status", invoice=invoice["id"], status=status)
                    last_statuses[invoice["id"]] = status
                require(status not in {"expired", "cancelled"}, message=f"on-time live payment closed as {status}")
                if status not in {"paid", "overpaid"}:
                    complete = False
                    continue
                if not any(sweep["status"] == "final" for sweep in view["sweeps"]):
                    complete = False
                if invoice.get("expect_refund") and not any(refund["status"] == "final" for refund in view["refunds"]):
                    complete = False
            if complete:
                return
            await asyncio.sleep(10)
        raise RuntimeError("Arbitrum live payments or outgoing operations did not finalize within one hour")

    async def verify_final_invoices(self, invoices: list[dict]) -> None:
        for invoice in invoices:
            final_view = await self.gateway.read_public_invoice(invoice["id"])
            require(final_view["chain"]["id"] == "arbitrum", message="payment settled on the wrong network")
            if invoice.get("expect_refund"):
                refunds = [refund for refund in final_view["refunds"] if refund["status"] == "final"]
                require(
                    any(
                        refund["to_address"] == self.payer.address and Decimal(refund["amount"]) >= Decimal("1.49")
                        for refund in refunds
                    ),
                    message="overpay refund amount or recipient differs",
                )
            self.log.write(
                "scenario_passed", invoice=invoice["id"], chain=final_view["chain"]["id"], status=final_view["status"]
            )


if __name__ == "__main__":
    flow = ArbitrumLiveFlow(ArbitrumLiveSettings())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-invoices", nargs="+", metavar="INVOICE_ID", default=[])
    parser.add_argument("--refund-invoice", metavar="INVOICE_ID")
    options = parser.parse_args()
    sys.exit(
        uvloop.run(flow.run(resumed_invoice_ids=options.resume_invoices, refund_invoice_id=options.refund_invoice))
    )
