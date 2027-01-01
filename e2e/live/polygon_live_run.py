"""One run on live Polygon: the chain, the operator CLI, the deployed gateway and the run's own payer and funds."""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
import sys
import time
from unittest import SkipTest

from eth_abi import encode
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from eth_typing import HexStr
from eth_utils import function_signature_to_4byte_selector, keccak
import httpx2
from live.live_flow import LiveDatabase, LiveFlowLog, PolygonLiveSettings, scrub_request_headers
from pydantic import BaseModel
from stack.flow_checks import require


class PolygonLiveChain:
    """Reads and sends. The operator key's own sends go through ``PolygonLiveOperator``, never through the nonces read
    here."""

    def __init__(
        self,
        http_client: httpx2.AsyncClient,
        *,
        # chains.toml key: the operator_nonces and outgoing_operations rows and the invoices' network.
        chain_key: str = "polygon",
        rpc_urls: tuple[str, ...] = (
            "https://polygon-bor-rpc.publicnode.com",
            "https://polygon.drpc.org",
            "https://tenderly.rpc.polygon.community",
        ),
        native_transfer_gas: int = 21_000,
        token_decimals: int = 6,
    ) -> None:
        self.http_client = http_client
        self.chain_key = chain_key
        self.rpc_urls = rpc_urls
        self.native_transfer_gas = native_transfer_gas
        # backend/chains.toml; both have ``token_decimals``.
        self.token_decimals = token_decimals
        self.token_addresses = {
            "USDC": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359",
            "USDT": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        }
        # The newest nonce each account had mined here: a load-balanced endpoint's lagging node hands back a used nonce.
        self.mined_nonces: dict[str, int] = {}
        # The newest block a receipt this run waited for was mined in; the leftovers' return reads balances there.
        self.newest_receipt_block = 0

    async def call_rpc(self, method: str, *params: object) -> object:
        """The first public endpoint that answers without an error. A load balancer's lagging backend can fail what
        another serves (publicnode answered a fresh transaction's receipt with "Archive requests require a personal
        token"), so an error moves to the next endpoint; only every endpoint failing raises."""
        failures = []
        for rpc_url in self.rpc_urls:
            request_body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
            try:
                reply = (await self.http_client.post(rpc_url, json=request_body)).json()
            except (httpx2.HTTPError, ValueError) as error:
                failures.append(f"{rpc_url}: {type(error).__name__}")
                continue
            if "error" in reply:
                failures.append(f"{rpc_url}: {reply['error']}")
                continue
            return reply["result"]
        raise AssertionError(f"{method}: no RPC answered ({failures})")

    async def read_quantity(self, method: str, *params: object) -> int:
        return int(str(await self.call_rpc(method, *params)), 16)

    async def broadcast_to_every_rpc(self, raw_transaction: str) -> dict[str, str]:
        """Send to every endpoint at once, for wide propagation; what each answered."""
        sends = [
            asyncio.create_task(self.send_to_rpc(rpc_url, raw_transaction=raw_transaction)) for rpc_url in self.rpc_urls
        ]
        try:
            await asyncio.wait(sends)
        except asyncio.CancelledError:
            # Ctrl-C: the sends are on their way, so they are let finish. What cleans up after them (a filled operator
            # nonce, the leftovers' return) must not start while one may still go out.
            await asyncio.wait(sends)
            raise
        return dict(zip(self.rpc_urls, [send.result() for send in sends], strict=True))

    async def send_to_rpc(self, rpc_url: str, *, raw_transaction: str) -> str:
        request_body = {"jsonrpc": "2.0", "id": 1, "method": "eth_sendRawTransaction", "params": [raw_transaction]}
        try:
            reply = (await self.http_client.post(rpc_url, json=request_body)).json()
        except (httpx2.HTTPError, ValueError) as error:
            return f"error {type(error).__name__}"
        if "error" not in reply:
            return "accepted"
        # Some endpoints answer the error as a bare string, not {code, message}.
        match reply["error"]:
            case dict() as error:
                return f"error {error.get('message')}"
            case error:
                return f"error {error}"

    async def read_native_balance(self, address: str, *, block_tag: str = "latest") -> int:
        return await self.read_quantity("eth_getBalance", address, block_tag)

    async def read_pending_nonce(self, address: str) -> int:
        return await self.read_quantity("eth_getTransactionCount", address, "pending")

    async def read_next_nonce(self, address: str) -> int:
        return max(await self.read_pending_nonce(address), self.mined_nonces.get(address, -1) + 1)

    async def read_receipt(self, transaction_hash: str) -> dict[str, str] | None:
        match await self.call_rpc("eth_getTransactionReceipt", transaction_hash):
            case dict() as receipt:
                return receipt
            case _:
                return None

    async def wait_for_receipt(self, transaction_hash: str, *, timeout_seconds: float = 180) -> dict[str, str]:
        deadline = time.monotonic() + timeout_seconds
        while (receipt := await self.read_receipt(transaction_hash)) is None:
            require(time.monotonic() < deadline, message=f"{transaction_hash} not mined in {timeout_seconds} s")
            await asyncio.sleep(2)
        self.newest_receipt_block = max(self.newest_receipt_block, int(receipt["blockNumber"], 16))
        require(receipt["status"] == "0x1", message=f"{transaction_hash} reverted")
        return receipt

    async def read_fees(self) -> tuple[int, int, int]:
        """(base fee, max fee, tip) the way the watcher picks them."""
        match await self.call_rpc("eth_getBlockByNumber", "latest", False):  # noqa: FBT003 (JSON-RPC takes its parameters by position)
            case {"baseFeePerGas": base_fee_text}:
                base_fee = int(str(base_fee_text), 16)
            case answer:
                raise AssertionError(f"the endpoint answered {answer!r}, not the latest block")
        # Polygon's pools take no tip under 25 gwei (https://docs.polygon.technology/tools/gas/polygon-gas-station.md).
        tip = max(await self.read_quantity("eth_maxPriorityFeePerGas"), 30 * 10**9)
        return base_fee, 2 * base_fee + tip, tip

    def sign_transaction(
        self,
        account: LocalAccount,
        *,
        nonce: int,
        to: str,
        value_wei: int,
        maximum_fee: int,
        tip: int,
        gas: int,
        call_data: bytes = b"",
    ) -> tuple[str, str]:
        """(the raw transaction, its hash)."""
        signed = account.sign_transaction({
            "type": 2, "chainId": 137, "nonce": nonce, "to": HexStr(to), "value": value_wei,
            "data": call_data, "gas": gas, "maxPriorityFeePerGas": tip, "maxFeePerGas": maximum_fee,
        })  # fmt: skip
        return "0x" + signed.raw_transaction.hex().removeprefix("0x"), "0x" + signed.hash.hex().removeprefix("0x")

    async def estimate_gas(self, account: LocalAccount, *, to: str, value_wei: int, call_data: bytes) -> int:
        """Without call data 21,000 for an account; more for a deposit that already holds the forwarder clone (it runs
        code)."""
        estimate_request = {"from": account.address, "to": to, "value": hex(value_wei)}
        if call_data:
            estimate_request["data"] = "0x" + call_data.hex()
        estimate = await self.read_quantity("eth_estimateGas", estimate_request)
        return self.native_transfer_gas if not call_data and estimate <= self.native_transfer_gas else estimate * 5 // 4

    async def fill_nonce(self, account: LocalAccount, *, nonce: int) -> str:
        """A 0-value transfer of the account to itself at a nonce taken but never sent, so the nonces after it can
        mine."""
        return await self.send(account, to=account.address, value_wei=0, nonce=nonce)

    async def send(
        self, account: LocalAccount, *, to: str, value_wei: int, call_data: bytes = b"", nonce: int | None = None
    ) -> str:
        """Send with the fees a wallet would pick, at the account's next nonce unless told otherwise, and wait until
        mined."""
        _, maximum_fee, tip = await self.read_fees()
        gas = await self.estimate_gas(account, to=to, value_wei=value_wei, call_data=call_data)
        nonce = await self.read_next_nonce(account.address) if nonce is None else nonce
        raw_transaction, transaction_hash = self.sign_transaction(
            account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=tip, gas=gas,
            call_data=call_data,
        )  # fmt: skip
        await self.broadcast_to_every_rpc(raw_transaction)
        await self.wait_for_receipt(transaction_hash)
        self.mined_nonces[account.address] = nonce
        return transaction_hash

    async def read_token_balance(self, address: str, *, symbol: str, block_tag: str = "latest") -> int:
        call_data = (
            "0x" + (function_signature_to_4byte_selector("balanceOf(address)") + encode(["address"], [address])).hex()
        )
        return await self.read_quantity("eth_call", {"to": self.token_addresses[symbol], "data": call_data}, block_tag)

    async def send_token(self, account: LocalAccount, *, symbol: str, to: str, base_units: int) -> str:
        return await self.send(
            account, to=self.token_addresses[symbol], value_wei=0, call_data=self.build_token_transfer(to, base_units=base_units)
        )  # fmt: skip

    def build_token_transfer(self, recipient: str, *, base_units: int) -> bytes:
        transfer_selector = function_signature_to_4byte_selector("transfer(address,uint256)")
        return transfer_selector + encode(["address", "uint256"], [recipient, base_units])

    async def wait_for_balance_change(
        self, read_balance: Callable[[], Awaitable[int]], *, before: int, expected_change: int
    ) -> int:
        """The change once it shows: a lagging node can still answer the balance from before the block."""
        deadline = time.monotonic() + 90
        while (change := await read_balance() - before) != expected_change:
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(3)
        return change

    async def read_pol_price_usd(self) -> Decimal:
        """Chainlink's POL/USD feed on Polygon (chains.toml), ``latestRoundData`` answer with 8 decimals."""
        reply = str(
            await self.call_rpc(
                "eth_call", {"to": "0xAB594600376Ec9fD91F8e885dADF0CE036862dE0", "data": "0xfeaf968c"}, "latest"
            )
        )
        return Decimal(int(reply[2 + 64 : 2 + 128], 16)).scaleb(-8)

    def to_wei(self, amount_text: str) -> int:
        return int(Decimal(amount_text).scaleb(18))

    def to_token_units(self, amount_text: str) -> int:
        return int(Decimal(amount_text).scaleb(self.token_decimals))


class PolygonLiveOperator:
    """Takes each nonce as the watcher does, so the watcher's leak check never sees one it did not hand out, and leaves
    none taken but unused: with no sweeper keys the refund key signs every sweep, and one gap would stall them all."""

    def __init__(
        self,
        account: LocalAccount,
        *,
        chain: PolygonLiveChain,
        database: LiveDatabase,
        log: LiveFlowLog,
        active_operation_statuses: tuple[str, ...] = ("pending", "waiting_for_float", "broadcast", "mined"),
    ) -> None:
        self.active_operation_statuses = active_operation_statuses
        self.account = account
        self.chain = chain
        self.database = database
        self.log = log

    async def read_latest_nonce(self) -> int:
        """The highest ``latest`` count any endpoint answers: a lagging node's lower one would look like an unused
        nonce."""
        counts = []
        for rpc_url in self.chain.rpc_urls:
            request_body = {"jsonrpc": "2.0", "id": 1, "method": "eth_getTransactionCount",
                            "params": [self.account.address, "latest"]}  # fmt: skip
            try:
                reply = (await self.chain.http_client.post(rpc_url, json=request_body)).json()
                counts.append(int(str(reply["result"]), 16))
            except httpx2.HTTPError, ValueError, KeyError:
                continue
        require(bool(counts), message="no RPC answered the operator's nonce")
        return max(counts)

    async def read_next_nonce(self) -> int:
        rows = await self.database.fetch_rows(
            "SELECT next_nonce FROM operator_nonces WHERE chain_key = %s AND operator_address = %s",
            parameters=(self.chain.chain_key, self.account.address),
        )
        require(len(rows) == 1, message="the operator key has no operator_nonces row: let the watcher adopt it first")
        return int(rows[0][0])

    async def allocate_nonce(self) -> int:
        """The runner's order: the nonce is committed taken (autocommit) before anything is signed with it."""
        ((nonce,),) = await self.database.fetch_rows(
            "UPDATE operator_nonces SET next_nonce = next_nonce + 1 WHERE chain_key = %s AND operator_address = %s "
            "RETURNING next_nonce - 1", parameters=(self.chain.chain_key, self.account.address),
        )  # fmt: skip
        return int(nonce)

    async def fill_unused_nonce(self, nonce: int) -> None:
        """A failure is logged, not raised: the next run's ``prepare_nonces`` fills it."""
        try:
            filler_hash = await self.chain.fill_nonce(self.account, nonce=nonce)
        except Exception as error:  # noqa: BLE001 (any failure leaves it to the next run)
            self.log.write("unused_operator_nonce_fill_failed", nonce=nonce, error=f"{type(error).__name__}: {error}")
            return
        self.log.write("unused_operator_nonce_filled", nonce=nonce, transaction=filler_hash)

    async def send(self, *, to: str, value_wei: int, call_data: bytes = b"") -> str:
        """An operator send at a nonce from the allocator, waited until mined. Fees and gas are read first, so an RPC
        error or a reverting estimate takes no nonce; anything failing between taking the nonce and a broadcast some
        endpoint accepted fills that nonce at once. With no sweeper keys the refund key signs every sweep, so an
        unused nonce would hold all of them back."""
        _, maximum_fee, tip = await self.chain.read_fees()
        gas = await self.chain.estimate_gas(self.account, to=to, value_wei=value_wei, call_data=call_data)
        nonce = await self.allocate_nonce()
        try:
            raw_transaction, transaction_hash = self.chain.sign_transaction(
                self.account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=tip, gas=gas,
                call_data=call_data,
            )  # fmt: skip
            answers = await self.chain.broadcast_to_every_rpc(raw_transaction)
            require(
                any(answer == "accepted" or "already known" in answer.lower() for answer in answers.values()),
                message=f"no endpoint accepted the operator's send at nonce {nonce}: {answers}",
            )
        except BaseException:  # Ctrl-C included: the nonce is taken and nothing went out
            await self.fill_unused_nonce(nonce)
            raise
        await self.chain.wait_for_receipt(transaction_hash)
        self.chain.mined_nonces[self.account.address] = nonce
        return transaction_hash

    async def prepare_nonces(self) -> str | None:
        """None when the operator key may send; else why the run must not start. The chain is read before the row, as
        the watcher's leak check does. A nonce between them that no active operation holds was taken by a crashed run
        and never sent, or abandoned by an ended one: a 0-value transfer to itself uses it, so the nonces after it can
        mine."""
        latest_nonce = await self.read_latest_nonce()
        next_nonce_of_row = await self.read_next_nonce()
        if latest_nonce > next_nonce_of_row:
            return (f"the operator key's latest nonce {latest_nonce} is past the allocator's {next_nonce_of_row}: it was "
                    "used outside the gateway, and the watcher freezes it")  # fmt: skip
        held_rows = await self.database.fetch_rows(
            "SELECT nonce FROM outgoing_operations WHERE chain_key = %s AND operator_address = %s AND nonce >= %s "
            "AND status = ANY(%s)",
            parameters=(self.chain.chain_key, self.account.address, latest_nonce, list(self.active_operation_statuses)),
        )
        held_nonces = {int(nonce) for (nonce,) in held_rows}
        for nonce in range(latest_nonce, next_nonce_of_row):
            if nonce in held_nonces:
                continue
            filler_hash = await self.chain.fill_nonce(self.account, nonce=nonce)
            self.log.write("unused_operator_nonce_filled", nonce=nonce, transaction=filler_hash)
        return None

    async def count_operations_in_flight(self) -> int:
        ((in_flight,),) = await self.database.fetch_rows(
            "SELECT count(*) FROM outgoing_operations WHERE status = ANY(%s)",
            parameters=(list(self.active_operation_statuses),),
        )
        return in_flight


class PolygonLiveAccounts:
    """The operator and the throwaway payers derived from its key. No key is ever printed; an address is."""

    def __init__(self, operator_private_key: str) -> None:
        self.operator: LocalAccount = Account.from_key(operator_private_key)
        self.payer = self.derive_payer(0)
        # The two-senders scenario's second payer, funded from the payer; its leftover goes back at the end too.
        self.second_payer = self.derive_payer(1)

    def derive_payer(self, index: int) -> LocalAccount:
        """The same each run, so a crashed run's leftover is returned by the next one (a random in-memory
        key would strand it)."""
        seed = bytes(self.operator.key) + f"pay-7331 live e2e payer {index}".encode()
        return Account.from_key(keccak(seed))


class PolygonLiveGateway:
    """Invoices of the throwaway account, of the operator's account and as their payers see them. An invoice is the
    plain object the API sent."""

    def __init__(
        self, settings: PolygonLiveSettings, *, accounts: PolygonLiveAccounts, http_client: httpx2.AsyncClient
    ) -> None:
        self.settings = settings
        self.api_url = settings.api_url
        self.accounts = accounts
        self.http_client = http_client
        # The account routes take only the passkey session cookie, and a change needs the public origin as Origin.
        session_token = settings.account_session_token.get_secret_value() if settings.account_session_token else ""
        self.account_headers = {
            "Cookie": f"__Host-pay_account_session={session_token}",
            "Origin": settings.public_base_url.rstrip("/"),
        }
        operator_token = settings.operator_api_token.get_secret_value() if settings.operator_api_token else ""
        self.operator_account_headers = {"Authorization": f"Bearer {operator_token}"}
        # Invoices made with the operator account's token: read with it too, since the throwaway account cannot see them.
        self.operator_account_invoice_ids: set[str] = set()

    async def send(
        self, method: str, *, url: str, headers: dict[str, str] | None = None, json: object = None
    ) -> httpx2.Response:
        http_request = self.http_client.build_request(method, url, headers=headers, json=json)
        try:
            return await self.http_client.send(http_request)
        finally:
            scrub_request_headers(http_request)

    async def post_invoice_waiting_out_rate_limit(
        self, request_body: dict, *, headers: dict[str, str]
    ) -> httpx2.Response:
        """``POST /invoices``, waiting out a 429's ``Retry-After``: account invoice creation shares the per-network
        budget of 10 writes a minute (app/rate_limit_middleware.py), which bad_input_never_errors_500 spends on its
        own."""
        for _ in range(3):
            reply = await self.send("POST", url=f"{self.api_url}/invoices", headers=headers, json=request_body)
            if reply.status_code != 429:
                return reply
            await asyncio.sleep(int(reply.headers.get("Retry-After", "60")) + 1)
        return reply

    async def create_invoice(
        self, amount: str, *, note: str, symbol: str = "POL", refundable: bool = False, **fields: object
    ) -> dict:
        """Priced and paid in ``symbol``, its money going to the operator. ``refundable``: made by the operator's
        account with its API token and paying its own payout address, so the float refunds on it; without the token
        those scenarios are left out up front (``needs_operator_account``)."""
        destination = self.settings.refundable_destination if refundable else self.accounts.operator.address
        request_body = {"price": {"amount": amount, "currency": symbol}, "accepted_assets": {"polygon": [symbol]},
                        "note": note, "destination_address": destination, **fields}  # fmt: skip
        reply = await self.post_invoice_waiting_out_rate_limit(
            request_body, headers=self.operator_account_headers if refundable else self.account_headers
        )
        require(reply.status_code == 201, message=f"create invoice: {reply.status_code} {reply.text}")
        invoice = reply.json()
        if refundable:
            self.operator_account_invoice_ids.add(invoice["id"])
        return invoice

    async def read_invoice(self, invoice_id: str) -> dict:
        headers = (
            self.operator_account_headers if invoice_id in self.operator_account_invoice_ids else self.account_headers
        )
        reply = await self.send("GET", url=f"{self.api_url}/invoices/{invoice_id}", headers=headers)
        require(reply.status_code == 200, message=f"read invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def wait_for_invoice(
        self, invoice_id: str, *, description: str, condition: Callable[[dict], bool], timeout_seconds: float = 240
    ) -> dict:
        deadline = time.monotonic() + timeout_seconds
        while not condition(invoice := await self.read_invoice(invoice_id)):
            require(
                time.monotonic() < deadline,
                message=f"{invoice_id}: no {description} in {timeout_seconds:.0f} s (status {invoice['status']})",
            )
            await asyncio.sleep(2)
        return invoice

    async def wait_until_paid_and_swept(self, invoice_id: str) -> dict:
        return await self.wait_for_invoice(invoice_id, description="paid and swept", condition=self.is_paid_and_swept)

    async def wait_until_overpaid_and_refunded(self, invoice_id: str) -> dict:
        return await self.wait_for_invoice(
            invoice_id, description="overpaid, swept and refunded",
            condition=lambda current: current["status"] == "overpaid" and self.is_swept_final(current)
            and bool(current["refunds"]) and current["refunds"][-1]["status"] == "final",
        )  # fmt: skip

    def is_swept_final(self, invoice: dict) -> bool:
        return bool(invoice["sweeps"]) and all(sweep["status"] == "final" for sweep in invoice["sweeps"])

    def is_paid_and_swept(self, invoice: dict) -> bool:
        return invoice["status"] == "paid" and self.is_swept_final(invoice)

    async def request_signed_refund(self, invoice_id: str, *, signer: LocalAccount) -> httpx2.Response:
        """Ask for the payer's offer and sign it with ``signer`` (the payer, or someone pretending to be)."""
        invoice_url = f"{self.api_url}/public/invoices/{invoice_id}"
        offers = (await self.http_client.post(f"{invoice_url}/refund-offers")).json()["items"]
        offer = next(item for item in offers if item["to_address"] == self.accounts.payer.address)
        signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=signer.key).signature
        request_body = {"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")}
        return await self.http_client.post(f"{invoice_url}/refund-requests", json=request_body)

    async def read_public_invoice(self, invoice_id: str) -> dict:
        reply = await self.http_client.get(f"{self.api_url}/public/invoices/{invoice_id}")
        require(reply.status_code == 200, message=f"read invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def run_operator_cli(self, *arguments: str) -> tuple[int, str]:
        """(exit code, the end of its output). It runs where this process does and gets its whole environment, quieter
        logs on top (through ``env``)."""
        process = await asyncio.create_subprocess_exec(
            "env", "LOG_LEVEL=WARNING", sys.executable, "-m", "app.cli", *arguments,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        try:
            output, error_output = await process.communicate()
        finally:
            if process.returncode is None:  # interrupted: not left behind
                process.kill()
                await process.wait()
        return await process.wait(), (output.decode() + error_output.decode()).strip()[-600:]


class PolygonLiveScenario(BaseModel):
    # As the command line, the log and the summary name it.
    name: str
    run: Callable[[], Awaitable[dict[str, object]]]
    # POL the payer spends on it, gas included.
    payer_pol: Decimal
    # The float refunds on its invoice: made with the operator account's token, left out without it.
    needs_operator_account: bool = False
    # Tokens the payer gets from the operator up front (the operator key is the watcher's signer: no mid-run sends).
    payer_tokens: dict[str, str] = {}
    # Tokens the operator's float pays out itself during the scenario (on top of ``payer_tokens``), checked before the
    # run.
    float_payout_tokens: dict[str, str] = {}


class PolygonLiveFunds:
    """Funds the payer before the scenarios and returns both payers' leftovers after them."""

    def __init__(
        self,
        accounts: PolygonLiveAccounts,
        *,
        chain: PolygonLiveChain,
        operator: PolygonLiveOperator,
        minimum_refund_usd: Decimal,
        log: LiveFlowLog,
    ) -> None:
        self.accounts = accounts
        self.chain = chain
        self.operator = operator
        self.minimum_refund_usd = minimum_refund_usd
        self.log = log

    async def find_token_shortfalls(self, scenarios: Sequence[PolygonLiveScenario]) -> list[str]:
        """What the operator's token float lacks for the chosen scenarios: the payer's funding up front plus what the
        float itself pays out (a refund). The float is only the refund key's top-up target (chains.toml), so a
        run must not start and then fail at a funding transfer the float cannot cover."""
        needed_units: Counter[str] = Counter()
        scenarios_by_symbol: dict[str, list[str]] = {}
        for scenario in scenarios:
            for symbol, amount_text in [*scenario.payer_tokens.items(), *scenario.float_payout_tokens.items()]:
                needed_units[symbol] += self.chain.to_token_units(amount_text)
                scenarios_by_symbol.setdefault(symbol, []).append(scenario.name)
        shortfalls = []
        for symbol, units in needed_units.items():
            held_units = await self.chain.read_token_balance(self.accounts.operator.address, symbol=symbol)
            if held_units < units:
                scenario_names = ", ".join(dict.fromkeys(scenarios_by_symbol[symbol]))
                shortfalls.append(f"{symbol}: needs {Decimal(units).scaleb(-self.chain.token_decimals)}, the operator holds "
                                  f"{Decimal(held_units).scaleb(-self.chain.token_decimals)} (for {scenario_names})")  # fmt: skip
        return shortfalls

    async def require_refund_cover(self, excess_pol: Decimal) -> None:
        """Skip when the excess would be under the minimum refund or the float cannot pay it."""
        if not await self.is_refund_due(excess_pol):
            raise SkipTest(f"{excess_pol} POL is under the {self.minimum_refund_usd} USD minimum refund")
        operator_balance = await self.chain.read_native_balance(self.accounts.operator.address)
        if operator_balance < self.chain.to_wei(str(excess_pol)) + self.chain.to_wei("0.5"):
            raise SkipTest(f"the float cannot pay a {excess_pol} POL refund")

    async def is_refund_due(self, excess_pol: Decimal) -> bool:
        return excess_pol * await self.chain.read_pol_price_usd() >= self.minimum_refund_usd

    async def fund_payer(self, scenarios: Sequence[PolygonLiveScenario], *, operator_balance: int) -> None:
        """POL and tokens for every chosen scenario, one named twice counted twice. The operator keeps 0.5 POL."""
        payer = self.accounts.payer
        # 0.1 for the POL leftover's return, 0.1 more when tokens go back too.
        payer_funding_pol = sum((scenario.payer_pol for scenario in scenarios), Decimal("0.1"))
        payer_funding_pol += Decimal("0.1") if any(scenario.payer_tokens for scenario in scenarios) else 0
        payer_funding_pol = min(payer_funding_pol, Decimal(operator_balance - self.chain.to_wei("0.5")) / 10**18)
        funding_hash = await self.operator.send(
            to=payer.address, value_wei=self.chain.to_wei(str(payer_funding_pol.quantize(Decimal("0.0001"))))
        )
        self.log.write("payer_funded", payer=payer.address, pol=payer_funding_pol, transaction=funding_hash)
        token_funding: defaultdict[str, Decimal] = defaultdict(Decimal)
        for scenario in scenarios:
            for symbol, amount_text in scenario.payer_tokens.items():
                token_funding[symbol] += Decimal(amount_text)
        for symbol, amount in token_funding.items():
            token_hash = await self.send_operator_token(symbol, base_units=self.chain.to_token_units(str(amount)))
            self.log.write("payer_funded", payer=payer.address, token=symbol, amount=amount, transaction=token_hash)

    async def send_operator_token(self, symbol: str, *, base_units: int) -> str:
        """From the float to the payer."""
        return await self.operator.send(
            to=self.chain.token_addresses[symbol], value_wei=0,
            call_data=self.chain.build_token_transfer(self.accounts.payer.address, base_units=base_units),
        )  # fmt: skip

    async def return_leftovers(self) -> None:
        """Tokens, then POL, from both derived payers back to the operator; each endpoint's answer is logged. Balances
        are read at the newest block this run's own receipts reached: right after a payment, a lagging endpoint's
        `latest` still showed the paid tokens (the return reverted) and the POL before the payment's gas (every endpoint
        answered the return with an error). An endpoint without that block errors, so `call_rpc` asks the
        next."""
        operator_address = self.accounts.operator.address
        balance_block_tag = self.read_newest_block_tag()
        for account in [self.accounts.second_payer, self.accounts.payer]:
            for symbol in self.chain.token_addresses:
                token_units = await self.chain.read_token_balance(
                    account.address, symbol=symbol, block_tag=balance_block_tag
                )
                if token_units and await self.chain.read_native_balance(account.address):
                    token_hash = await self.chain.send_token(
                        account, symbol=symbol, to=operator_address, base_units=token_units
                    )
                    self.log.write("leftover_returned", account=account.address, token=symbol,
                                   amount=Decimal(token_units).scaleb(-self.chain.token_decimals), transaction=token_hash)  # fmt: skip
            _, maximum_fee, tip = await self.chain.read_fees()
            # 0.01 POL kept back: a lagging read can still show the balance before the token returns' gas. The key is
            # derived, so the next run returns it.
            balance = await self.chain.read_native_balance(account.address, block_tag=self.read_newest_block_tag())
            if (
                leftover_wei := balance - self.chain.native_transfer_gas * maximum_fee - self.chain.to_wei("0.01")
            ) <= 0:
                continue
            raw_transaction, leftover_hash = self.chain.sign_transaction(
                account, nonce=await self.chain.read_next_nonce(account.address), to=operator_address,
                value_wei=leftover_wei, maximum_fee=maximum_fee, tip=tip, gas=self.chain.native_transfer_gas,
            )  # fmt: skip
            answers = await self.chain.broadcast_to_every_rpc(raw_transaction)
            self.log.write("leftover_broadcast", account=account.address, transaction=leftover_hash, answers=answers)
            await self.chain.wait_for_receipt(leftover_hash)
            self.log.write("leftover_returned", account=account.address, pol=leftover_wei / 10**18,
                           transaction=leftover_hash)  # fmt: skip

    def read_newest_block_tag(self) -> str:
        return hex(self.chain.newest_receipt_block) if self.chain.newest_receipt_block else "latest"


class PolygonLiveRun:
    """One HTTP client, database and set of accounts, shared by the commands and every scenario. Building it sends and
    reads nothing."""

    def __init__(self, settings: PolygonLiveSettings) -> None:
        self.settings = settings
        self.log = LiveFlowLog(shows_time=True)
        self.accounts = PolygonLiveAccounts(settings.operator_private_key.get_secret_value())
        self.database = LiveDatabase(settings.database_url.get_secret_value())
        self.http_client = httpx2.AsyncClient(timeout=30, headers={"user-agent": "pay-7331-live-e2e"})
        self.chain = PolygonLiveChain(self.http_client)
        self.gateway = PolygonLiveGateway(settings, accounts=self.accounts, http_client=self.http_client)
        self.operator = PolygonLiveOperator(
            self.accounts.operator, chain=self.chain, database=self.database, log=self.log
        )
        self.funds = PolygonLiveFunds(
            self.accounts,
            chain=self.chain,
            operator=self.operator,
            minimum_refund_usd=settings.minimum_refund_usd,
            log=self.log,
        )
