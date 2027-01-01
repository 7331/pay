"""One blockchain node over raw JSON-RPC, parsed here because libraries stumble over Polygon's blocks. A node that rate
limits us is left alone for as long as it asks, and calls to it raise without sending anything. A node is asked for
nothing else until it has shown that it serves the configured chain."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from itertools import batched, count
import ssl
import time
from typing import Literal

from eth_abi import decode, encode
from eth_abi.exceptions import DecodingError
from eth_utils import function_signature_to_4byte_selector
import httpx2
from pydantic import JsonValue
from pydantic_core import from_json, to_json
import structlog

from app.infrastructure.evm_rpc_api import reply_parser
from app.infrastructure.evm_rpc_api.configuration import MULTICALL3_CHUNK_SIZE
from app.infrastructure.evm_rpc_api.enums import GasEstimateProblem
from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockHeads,
    BlockTransactions,
    JSONRPCError,
    LogEntry,
    MinedTransaction,
    Multicall3Call,
    Multicall3Result,
    TransactionReceipt,
)
from app.infrastructure.evm_rpc_api.multicall3_codec import MULTICALL3_ADDRESS
from app.infrastructure.evm_rpc_api.rpc_provider import find_rpc_provider

logger = structlog.get_logger(__name__)

# Mints and burns name it in a Transfer's `from` or `to` (EIP-20, https://eips.ethereum.org/EIPS/eip-20); no key signs
# for it and tokens revert a transfer to it.
# constant: the address EIP-20 fixes for a mint and a burn, which money rules of several domains compare with
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


class EVMRPCEndpoint:
    """One JSON-RPC endpoint. Every method is one request or one batch request."""

    def __init__(
        self,
        rpc_url: str,
        *,
        chain_id: int,
        is_trusted: bool = False,
        http_client: httpx2.AsyncClient | None = None,
        # The whole exchange, connecting and the reply's body included; httpx2 bounds each step of it by the same.
        request_timeout_seconds: float = 30.0,
        # For a rate limit that names no time itself.
        default_rate_limit_pause_seconds: int = 10,
    ) -> None:
        self.rpc_url = rpc_url
        # A trusted node's word is enough; any other one's needs a second provider (``EVMRPCClient``).
        self.is_trusted = is_trusted
        self.provider = find_rpc_provider(rpc_url)
        self.chain_id = chain_id
        self.chain_id_is_verified = False
        self.host = httpx2.URL(rpc_url).host
        self.json_rpc_batch_size = self.find_json_rpc_batch_size()
        self.request_ids = count()
        self.request_timeout_seconds = request_timeout_seconds
        self.default_rate_limit_pause_seconds = default_rate_limit_pause_seconds
        # The operating system's certificate authorities, and no proxy or .netrc taken from the environment. No
        # retries: a failed tick fails over to the next endpoint instead.
        self.http_client = (
            http_client
            if http_client is not None
            else httpx2.AsyncClient(
                timeout=request_timeout_seconds,
                # One connection per request: a public endpoint closes idle ones at times of its own, and a request sent
                # on a connection being closed fails.
                limits=httpx2.Limits(max_connections=100, max_keepalive_connections=0),
                follow_redirects=True,
                # httpx2 raises once it has followed more than this, so the tenth redirect fails.
                max_redirects=9,
                trust_env=False,
                verify=ssl.create_default_context(),
            )
        )
        # time.monotonic() before which this endpoint gets no request (module docstring).
        self.rate_limited_until = 0.0

    def find_json_rpc_batch_size(self) -> int:
        """Smaller batches where a host caps them, matched on the URL's host or any subdomain of it, so a keyed URL of
        the same provider added later gets the same cap (2026-10-13); 50 on any other."""
        # dRPC's free plan: "Batch requests are limited to 3 items to prevent bypassing rate limits"
        # (https://drpc.org/docs/howitworks/ratelimiting); a batch of 50 got HTTP 500 with code 31 in every entry, "Batch
        # of more than 3 requests are not allowed on free plan" (10 passed once; the documented cap is kept).
        # QuickNode's public endpoint: a batch of 50 got 30 entries of -32007 "20/second request limit reached", one of
        # 20 passed; its limits are not documented in the sources checked, so 10 leaves room for a second batch in a
        # second.
        for capped_host, batch_size in (("drpc.org", 3), ("quiknode.pro", 10)):
            if self.host == capped_host or self.host.endswith("." + capped_host):
                return batch_size
        # publicnode, Tenderly and Pocket answered 50 with no error entry (2026-10-13); public endpoints reject very large
        # batches.
        return 50

    def is_rate_limited(self) -> bool:
        return time.monotonic() < self.rate_limited_until

    def raise_if_rate_limited(self, method: str) -> None:
        if self.is_rate_limited():
            raise httpx2.TransportError(f"{method}: endpoint set aside after a rate limit")

    def compute_rate_limit_pause_seconds(self, retry_after: str | None, *, default_pause_seconds: int) -> int:
        """How long to set an endpoint aside: its ``Retry-After`` (delay seconds or an HTTP-date) within
        ten minutes, else ``default_pause_seconds``."""
        if not retry_after:
            return default_pause_seconds
        text = retry_after.strip()
        # delay-seconds = 1*DIGIT, ASCII digits only (RFC 9110); nine digits are already years, past the cap.
        if text.isascii() and text.isdigit() and len(text) <= 9:
            seconds = int(text)
        else:
            try:
                seconds = int((parsedate_to_datetime(text) - datetime.now(UTC)).total_seconds())
            except TypeError, ValueError:
                return default_pause_seconds
        # A Retry-After further out than this is capped: the endpoint is tried again then and can set itself aside anew.
        return max(1, min(seconds, 600))

    def find_rate_limit_pause_seconds(self, error: JSONRPCError) -> int | None:
        """The seconds to wait after a JSON-RPC rate limit that names no time; None for any other error."""
        # QuickNode's -32007 per-second, -32008 per-minute, -32011 method and -32029 rate limits
        # (https://www.quicknode.com/docs/ethereum/error-references, which also answers HTTP 429 and asks callers to
        # honour Retry-After). Not -32005: EIP-1474 calls it only "Limit exceeded", and QuickNode's references list it
        # for a range, result count, batch or timeout too large, which the watcher narrows (``is_log_range_too_large``).
        # dRPC's, publicnode's, Tenderly's and Pocket's rate-limit replies are not documented in the sources checked; a
        # 429 from any of them is caught by its status.
        match error.code:
            case -32008:
                return 60
            case -32007 | -32011 | -32029:
                return self.default_rate_limit_pause_seconds
            case _:
                return None

    def set_aside_for_rate_limit(self, *, retry_after: str | None, default_pause_seconds: int) -> None:
        pause_seconds = self.compute_rate_limit_pause_seconds(retry_after, default_pause_seconds=default_pause_seconds)
        self.rate_limited_until = max(self.rate_limited_until, time.monotonic() + pause_seconds)
        # The host, never the URL: a configured URL may carry a key in its path.
        logger.warning(
            "An RPC endpoint rate limited us; it gets no request until its pause ends",
            endpoint_host=self.host,
            pause_seconds=pause_seconds,
        )

    def set_aside_if_rate_limited(self, status_code: int, *, retry_after: str | None) -> bool:
        """True for a 429, or a 503 with Retry-After: the endpoint then gets no request until its pause ends."""
        # Rate limiting (2026-10-14). HTTP 429 Too Many Requests (https://www.rfc-editor.org/rfc/rfc6585#section-4) may
        # carry Retry-After as seconds or an HTTP-date (https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3), and so
        # may a 503.
        rate_limited = status_code == HTTPStatus.TOO_MANY_REQUESTS or (
            status_code == HTTPStatus.SERVICE_UNAVAILABLE and retry_after is not None
        )
        if rate_limited:
            self.set_aside_for_rate_limit(
                retry_after=retry_after, default_pause_seconds=self.default_rate_limit_pause_seconds
            )
        return rate_limited

    def find_error(self, reply: dict[str, object], *, retry_after: str | None = None) -> JSONRPCError | None:
        """The reply's error, after setting the endpoint aside when it is a rate limit."""
        error = reply_parser.find_error(reply)
        if error is not None and (pause_seconds := self.find_rate_limit_pause_seconds(error)) is not None:
            self.set_aside_for_rate_limit(retry_after=retry_after, default_pause_seconds=pause_seconds)
        return error

    def is_insufficient_funds(self, error: JSONRPCError) -> bool:
        return "insufficient funds" in error.message

    def find_gas_estimate_problem(self, error: JSONRPCError) -> GasEstimateProblem | None:
        if self.find_rate_limit_pause_seconds(error) is not None:
            return None
        if error.code == 3 or any(
            marker in error.message for marker in ("revert", "execution reverted", "invalid opcode")
        ):
            return GasEstimateProblem.REVERTS
        return GasEstimateProblem.INSUFFICIENT_FUNDS if self.is_insufficient_funds(error) else None

    def is_log_range_too_large(self, error: JSONRPCError, *, http_status_code: int) -> bool:
        """False for a rate limit, whose words ("request limit reached") must never read as a range, and for blocks the
        endpoint does not serve, which no other range brings back."""
        if self.find_rate_limit_pause_seconds(error) is not None:
            return False
        # How nodes reject an eth_getLogs, matched in the lowercased JSON-RPC error message (measured 2026-10-12 on the
        # endpoints chains.toml lists; the execution-apis spec leaves limits and their errors to each node). History
        # first: publicnode's archive error names no range, and a narrower range never passes it.
        history_missing_markers = (
            "archive requests require",  # publicnode: logs past its history, 98 blocks to over 100,000 back (HTTP 403)
            "historical state is not available",  # Pocket's portal, from a pruned supplier
            # geth's PrunedHistoryError, code 4444 (go-ethereum master, core/history/historymode.go, read 2026-10-12)
            "pruned history unavailable",
        )
        if any(marker in error.message for marker in history_missing_markers):
            return False
        range_too_large_markers = (
            # dRPC's free plan, "ranges over 10000 blocks are not supported", for any range over 101 blocks (HTTP 400)
            "ranges over",
            "max allowed range",  # tenderly.rpc.polygon.community over 10,000 blocks (HTTP 413)
            "is limited to a",  # QuickNode's public endpoint, "eth_getLogs is limited to a 10,000 range" (HTTP 413)
            "exceeds the limit",  # "block span 49999 of range [...] exceeds the limit 10000" (seen from rpc.sentio.xyz)
            "range is over limit",  # "Requested range is over limit of 100" (seen from Tatum)
            "exceed maximum block range",  # publicnode, -32701 "exceed maximum block range: 10000" (2026-10-14)
            # Bor's own cap, "block range exceeds configured limit" (maticnetwork/bor develop, eth/filters/api.go, read
            # 2026-10-12), and other nodes' "block range too large". Not Bor's "invalid block range params": that is a
            # `toBlock` past the answering node's head, which no narrower range fixes.
            "block range exceeds",
            "block range too",
            "block range is too",
            "too many results",  # "too many results: the result count exceeds the limit"
            # Tenderly, "Query returned more than 3000 results" (https://docs.tenderly.co/node-rpc/overview)
            "returned more than",
            "more than 10000 results",  # dRPC caps a reply at 10,000 logs (https://drpc.org/docs/howitworks/ratelimiting)
            # dRPC's free nodes stop a request at 2 s (same page) and Pocket answered "relay timeout exceeded" (HTTP 504)
            # on 3 of 40 deep 2,000-block reads: a narrower range is quicker
            "timeout",
            "timed out",
        )
        # A 413 means the range is too large whatever its message says (Tenderly and QuickNode answer 413 to one).
        return http_status_code == HTTPStatus.CONTENT_TOO_LARGE or any(
            marker in error.message for marker in range_too_large_markers
        )

    def describe_error(self, method: str, *, error: JSONRPCError) -> str:
        return f"{method}: JSON-RPC error {error.code}: {error.message[:200]}"

    def read_result(self, method: str, *, reply: object) -> object:
        reply_object = reply_parser.read_object(reply)
        if (error := self.find_error(reply_object)) is not None:
            raise httpx2.RemoteProtocolError(self.describe_error(method, error=error))
        return reply_object.get("result")

    def build_request(self, method: str, *, parameters: list[JsonValue]) -> dict[str, JsonValue]:
        return {"id": next(self.request_ids), "jsonrpc": "2.0", "method": method, "params": parameters}

    async def post_http(
        self, description: str, *, payload: JsonValue, read_error_body: bool
    ) -> tuple[int, str | None, bytes]:
        """POST ``payload`` over ``self.http_client``, scrubbing ``httpx2`` errors so ``self.rpc_url`` (which may carry
        an API key) never escapes on an exception's message, request, response, cause, or context."""
        self.raise_if_rate_limited(description)
        scrubbed_error: httpx2.HTTPError | None = None
        try:
            async with (
                asyncio.timeout(self.request_timeout_seconds),
                self.http_client.stream(
                    "POST",
                    self.rpc_url,
                    content=to_json(payload),
                    headers={
                        "Connection": "close",
                        "Content-Type": "application/json",
                        # The name these requests have always gone out under: a public endpoint may filter or limit by it.
                        "User-Agent": "web3.py/8.0.0/web3.providers.rpc.async_rpc.AsyncHTTPProvider",
                    },
                ) as response,
            ):
                status_code = response.status_code
                # The first header when a proxy added a second one.
                retry_after = next(iter(response.headers.get_list("retry-after")), None)
                body = (
                    b"" if not read_error_body and status_code >= httpx2.codes.BAD_REQUEST else await response.aread()
                )
        except TimeoutError:
            scrubbed_error = httpx2.ReadTimeout(
                f"{description}: {self.host}: no complete reply within {self.request_timeout_seconds} s"
            )
        except httpx2.TimeoutException as error:
            scrubbed_error = httpx2.ReadTimeout(f"{description}: {self.host}: {type(error).__name__}")
        except httpx2.HTTPError as error:
            scrubbed_error = httpx2.TransportError(f"{description}: {self.host}: {type(error).__name__}")
        else:
            return status_code, retry_after, body
        # Raised outside the except block so Python never attaches the original URL-bearing error as __context__.
        raise scrubbed_error

    async def serves_configured_chain(self) -> bool:
        """Asks the node until it has once answered the configured chain id, then never again."""
        if self.chain_id_is_verified:
            return True
        served_chain_id = await self.read_chain_id()
        self.chain_id_is_verified = served_chain_id == self.chain_id
        if not self.chain_id_is_verified:
            logger.error(
                "An RPC endpoint serves another chain; nothing is read from it or sent to it",
                endpoint_host=self.host,
                served_chain_id=served_chain_id,
                configured_chain_id=self.chain_id,
            )
        return self.chain_id_is_verified

    async def raise_if_on_another_chain(self) -> None:
        """Before every request, so a node that was down at the start is checked once it is back. Not a
        ``RemoteProtocolError``, which the log reads take for an answer about the chain."""
        if not await self.serves_configured_chain():
            raise httpx2.TransportError(f"{self.host} does not serve chain {self.chain_id}")

    async def send(self, description: str, *, payload: JsonValue) -> object:
        await self.raise_if_on_another_chain()
        return await self.send_to_any_chain(description, payload=payload)

    async def send_to_any_chain(self, description: str, *, payload: JsonValue) -> object:
        """Without the chain check, which itself has to ask the node."""
        status_code, retry_after, body = await self.post_http(description, payload=payload, read_error_body=False)
        if status_code >= httpx2.codes.BAD_REQUEST:
            self.set_aside_if_rate_limited(status_code, retry_after=retry_after)
            raise httpx2.RemoteProtocolError(f"{description}: HTTP {status_code}")
        decoded: object = None
        decoded_json = False
        try:
            decoded = from_json(body)
            decoded_json = True
        except ValueError:
            decoded_json = False
        if not decoded_json:
            raise httpx2.DecodingError(f"{description}: {self.host}: the reply is not JSON")
        return decoded

    async def request(self, method: str, *, parameters: list[JsonValue]) -> dict[str, object]:
        """The whole reply, for the methods whose errors a caller acts on."""
        payload = self.build_request(method, parameters=parameters)
        return reply_parser.read_object(await self.send(method, payload=payload))

    async def call_method(self, method: str, *, parameters: list[JsonValue]) -> object:
        return self.read_result(method, reply=await self.request(method, parameters=parameters))

    async def call_method_batch(self, method: str, *, parameter_lists: Sequence[list[JsonValue]]) -> list[object]:
        """One JSON-RPC batch per ``json_rpc_batch_size`` requests of the same method; results in request order. A
        single request goes out alone, since Pocket's portal answers a batch of one without its list (2026-12-31).
        Any entry's error fails the whole call (the tick retries on the next endpoint): a batch answers each entry on
        its own (Tenderly: "If a particular request fails, the batch request still returns a 200 OK HTTP status",
        https://docs.tenderly.co/node-rpc/overview), so a rate-limited entry next to good ones (QuickNode's -32007,
        2026-10-13) is never taken as data."""
        results: list[object] = []
        for chunk in batched(parameter_lists, self.json_rpc_batch_size, strict=False):
            if len(chunk) == 1:
                results.append(await self.call_method(method, parameters=chunk[0]))
                continue
            requests = [self.build_request(method, parameters=parameters) for parameters in chunk]
            reply = await self.send(f"{method} batch", payload=list(requests))
            if (replies := reply_parser.read_batch_replies(reply)) is None:
                self.read_result(method, reply=reply)
                raise httpx2.RemoteProtocolError(f"{method} batch: reply is not a list")
            if len(replies) != len(chunk):
                raise httpx2.RemoteProtocolError(f"{method} batch: {len(replies)} replies for {len(chunk)} requests")
            matched_replies = reply_parser.match_batch_replies(
                replies, request_ids=[request["id"] for request in requests]
            )
            # Unmatched ones are still read in the order received: an error entry without an ``id`` says what is wrong.
            ordered_replies = matched_replies if matched_replies is not None else replies
            chunk_results = [self.read_result(method, reply=entry) for entry in ordered_replies]
            if matched_replies is None:
                raise httpx2.RemoteProtocolError(f"{method} batch: the replies do not match the requests' ids")
            results.extend(chunk_results)
        return results

    async def read_chain_id(self) -> int:
        reply = await self.send_to_any_chain("eth_chainId", payload=self.build_request("eth_chainId", parameters=[]))
        return reply_parser.hex_to_int(self.read_result("eth_chainId", reply=reply))

    async def read_block_heads(self) -> BlockHeads:
        latest, finalized = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[["latest", False], ["finalized", False]]
        )
        return BlockHeads(
            latest=reply_parser.parse_block_head(latest), finalized=reply_parser.parse_block_head(finalized)
        )

    async def read_block_heads_by_number(self, block_numbers: Sequence[int]) -> list[BlockHead]:
        replies = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[[hex(number), False] for number in block_numbers]
        )
        return [reply_parser.parse_block_head(reply) for reply in replies]

    async def read_blocks_with_transactions(self, block_numbers: Sequence[int]) -> list[BlockTransactions]:
        replies = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[[hex(number), True] for number in block_numbers]
        )
        return [reply_parser.parse_block_transactions(reply) for reply in replies]

    def block_reference(self, block_hash: str | None) -> JsonValue:
        """EIP-1898 block parameter: pinned to ``block_hash`` (canonical only), or ``latest``."""
        if block_hash is None:
            return "latest"
        return {"blockHash": block_hash, "requireCanonical": True}

    async def call_contract(self, target_address: str, *, call_data: bytes, block_hash: str | None = None) -> bytes:
        result = await self.call_method(
            "eth_call",
            parameters=[{"to": target_address, "data": "0x" + call_data.hex()}, self.block_reference(block_hash)],
        )
        return reply_parser.hex_to_bytes(result)

    async def aggregate3(self, calls: Sequence[Multicall3Call], *, block_hash: str | None) -> list[Multicall3Result]:
        """Multicall3 ``aggregate3`` in chunks of ``MULTICALL3_CHUNK_SIZE``, each pinned to ``block_hash`` (or
        ``latest``). Every call allows failure; a failed call comes back with ``succeeded`` False."""
        results: list[Multicall3Result] = []
        aggregate3_selector = function_signature_to_4byte_selector("aggregate3((address,bool,bytes)[])")
        for chunk in batched(calls, MULTICALL3_CHUNK_SIZE, strict=False):
            call_data = aggregate3_selector + encode(
                ["(address,bool,bytes)[]"], [[(call.target, True, call.call_data) for call in chunk]]
            )
            return_data = await self.call_contract(MULTICALL3_ADDRESS, call_data=call_data, block_hash=block_hash)
            try:
                (decoded,) = decode(["(bool,bytes)[]"], return_data)
            except (DecodingError, ValueError, OverflowError) as error:
                raise httpx2.RemoteProtocolError("aggregate3: undecodable return") from error
            if len(decoded) != len(chunk):
                raise httpx2.RemoteProtocolError("aggregate3: result count differs from call count")
            results.extend(Multicall3Result(succeeded=succeeded, return_data=data) for succeeded, data in decoded)
        return results

    async def read_logs(
        self, *, addresses: Sequence[str], topics: list[JsonValue], from_block: int, to_block: int
    ) -> list[LogEntry] | None:
        """None when the range is too large for this endpoint: a narrower one may pass. ``httpx2.RemoteProtocolError`` only
        when the node itself answered with an error."""
        log_filter: JsonValue = {
            "address": list(addresses),
            "topics": topics,
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
        }
        await self.raise_if_on_another_chain()
        payload = self.build_request("eth_getLogs", parameters=[log_filter])
        # dRPC (400), publicnode (403), Tenderly and QuickNode (413) put their log errors in an error status's body.
        status_code, retry_after, body = await self.post_http("eth_getLogs", payload=payload, read_error_body=True)
        if self.set_aside_if_rate_limited(status_code, retry_after=retry_after):
            raise httpx2.TransportError(f"eth_getLogs: HTTP {status_code}")
        reply: dict[str, object] | None = None
        try:
            reply = reply_parser.read_object(from_json(body))
        except ValueError, httpx2.RemoteProtocolError:
            reply = None
        if reply is None:
            # With no JSON-RPC body a 413 means the range is too large too.
            if status_code == HTTPStatus.CONTENT_TOO_LARGE:
                return None
            raise httpx2.TransportError(f"eth_getLogs: HTTP {status_code}, no JSON-RPC reply")
        if (error := self.find_error(reply, retry_after=retry_after)) is not None:
            if self.is_log_range_too_large(error, http_status_code=status_code):
                return None
            raise httpx2.RemoteProtocolError(self.describe_error("eth_getLogs", error=error))
        if status_code == HTTPStatus.CONTENT_TOO_LARGE:
            return None
        if not httpx2.codes.is_success(status_code):
            raise httpx2.TransportError(f"eth_getLogs: HTTP {status_code}")
        return [reply_parser.parse_log_entry(entry) for entry in reply_parser.read_list(reply.get("result"))]

    async def read_transaction_receipts(self, transaction_hashes: Sequence[str]) -> list[TransactionReceipt | None]:
        """Receipts in request order; None for a transaction not mined (or not known) at this endpoint."""
        replies = await self.call_method_batch(
            "eth_getTransactionReceipt", parameter_lists=[[transaction_hash] for transaction_hash in transaction_hashes]
        )
        return [reply_parser.parse_receipt(reply) if reply is not None else None for reply in replies]

    async def read_transaction_by_hash(self, transaction_hash: str) -> MinedTransaction | Literal["pending"] | None:
        """``eth_getTransactionByHash``: null when the endpoint knows no such transaction, ``blockNumber`` null while
        it is pending (https://ethereum.org/en/developers/docs/apis/json-rpc/#eth_gettransactionbyhash)."""
        if (reply := await self.call_method("eth_getTransactionByHash", parameters=[transaction_hash])) is None:
            return None
        if reply_parser.read_object(reply).get("blockNumber") is None:
            return "pending"
        return reply_parser.parse_mined_transaction(reply)

    async def read_mined_transaction(self, transaction_hash: str) -> MinedTransaction | None:
        """The top-level transaction; None when this endpoint does not know it or it is not mined yet."""
        match await self.read_transaction_by_hash(transaction_hash):
            case MinedTransaction() as transaction:
                return transaction
            case _:
                return None

    async def read_addresses_with_code(self, addresses: Sequence[str]) -> set[str]:
        """The subset of ``addresses`` that are contracts at ``latest``. An EIP-7702 delegated account is not one:
        its key still signs (``personal_sign`` included). The zero address counts as one without a read: it has no
        code, but it is a mint's ``from``, not a sender anyone can be paid back at, so its money is the owner's to
        settle like a contract's (2026-10-13)."""
        zero_addresses = {address for address in addresses if address.lower() == ZERO_ADDRESS}
        if not (addresses_to_read := [address for address in addresses if address not in zero_addresses]):
            return zero_addresses
        replies = await self.call_method_batch(
            "eth_getCode", parameter_lists=[[address, "latest"] for address in addresses_to_read]
        )
        return zero_addresses | {
            address
            for address, code in zip(addresses_to_read, replies, strict=True)
            if reply_parser.is_contract_code(reply_parser.read_text(code))
        }

    async def read_transaction_count(self, address: str, *, block_tag: str) -> int:
        return reply_parser.hex_to_int(
            await self.call_method("eth_getTransactionCount", parameters=[address, block_tag])
        )

    async def read_transaction_counts(self, addresses: Sequence[str], *, block_tag: str) -> list[int]:
        """Each address's ``eth_getTransactionCount`` at ``block_tag``, in one batch, in request order."""
        replies = await self.call_method_batch(
            "eth_getTransactionCount", parameter_lists=[[address, block_tag] for address in addresses]
        )
        return [reply_parser.hex_to_int(reply) for reply in replies]

    async def read_native_balance(self, address: str) -> int:
        return reply_parser.hex_to_int(await self.call_method("eth_getBalance", parameters=[address, "latest"]))

    async def read_max_priority_fee_per_gas(self) -> int:
        return reply_parser.hex_to_int(await self.call_method("eth_maxPriorityFeePerGas", parameters=[]))

    async def estimate_gas(
        self, *, sender_address: str, target_address: str, call_data: bytes, value: int
    ) -> int | GasEstimateProblem:
        reply = await self.request(
            "eth_estimateGas",
            parameters=[
                {"from": sender_address, "to": target_address, "data": "0x" + call_data.hex(), "value": hex(value)}
            ],
        )
        if (error := self.find_error(reply)) is not None:
            if (problem := self.find_gas_estimate_problem(error)) is not None:
                return problem
            raise httpx2.RemoteProtocolError(self.describe_error("eth_estimateGas", error=error))
        return reply_parser.hex_to_int(reply.get("result"))

    async def send_raw_transaction(self, raw_transaction: bytes) -> bool:
        """Broadcast. True also when the node already has the transaction or its nonce; False when the sender cannot
        pay for it."""
        reply = await self.request("eth_sendRawTransaction", parameters=["0x" + raw_transaction.hex()])
        # Answers that mean "this exact transaction, or one at its nonce, is already in": not a failure, the receipt
        # reconciliation decides what mined.
        if (error := self.find_error(reply)) is None or any(
            marker in error.message
            for marker in ("already known", "known transaction", "nonce too low", "already imported")
        ):
            return True
        if self.is_insufficient_funds(error):
            return False
        raise httpx2.RemoteProtocolError(self.describe_error("eth_sendRawTransaction", error=error))

    async def close(self) -> None:
        await self.http_client.aclose()
