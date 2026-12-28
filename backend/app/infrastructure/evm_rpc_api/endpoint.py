"""One EVM JSON-RPC endpoint: its requests, and the pause it is given once it rate limits us.

Requests go out as raw JSON-RPC (single or batched, ``JsonRpcTransport``) and are parsed here into ``models.py``
models, with no library's own block formatters in the way (their POA quirks on Polygon). ``eth_getLogs`` alone goes over
a client of its own, so a refusal sent with a non-2xx status keeps its message and is told apart: a range or
result-count refusal (the watcher narrows the range) from a history refusal (the tick fails over). Reads pinned
to a block use EIP-1898's ``{"blockHash": ..., "requireCanonical": true}`` (https://eips.ethereum.org/EIPS/eip-1898).

An endpoint that rate limits us (HTTP 429, or a rate-limit JSON-RPC error, ``RATE_LIMIT_ERROR_CODES``) is set aside
for its ``Retry-After`` or ``DEFAULT_RATE_LIMIT_PAUSE_SECONDS`` (2026-10-14): until then a call to it raises
a ``rate_limited`` failure without sending anything, and ``fail_over`` passes over it while another endpoint is free.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import batched
import time
from urllib.parse import urlsplit

from eth_abi import decode, encode
from eth_utils import function_signature_to_4byte_selector
import httpx
from pydantic import JsonValue

from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.failure_builder import EvmRpcFailureBuilder
from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader
from app.infrastructure.evm_rpc_api.json_rpc_error_classifier import (
    DEFAULT_RATE_LIMIT_PAUSE_SECONDS,
    HTTP_STATUS_PAYLOAD_TOO_LARGE,
    JsonRpcErrorClassifier,
)
from app.infrastructure.evm_rpc_api.json_rpc_transport import JsonRpcTransport
from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockHeads,
    BlockTransactions,
    EvmRpcEndpointRateLimited,
    LogEntry,
    MinedTransaction,
    Multicall3Call,
    Multicall3Result,
    PendingTransaction,
    TransactionReceipt,
)
from app.infrastructure.evm_rpc_api.multicall3_codec import MULTICALL3_ADDRESS, MULTICALL3_CHUNK_SIZE
from app.infrastructure.evm_rpc_api.reply_parser import EvmReplyParser
from app.shared.logging import EventLogger

logger = EventLogger(__name__)

# Mints and burns name it in a Transfer's `from` or `to` (EIP-20, https://eips.ethereum.org/EIPS/eip-20); no key signs
# for it and tokens refuse a transfer to it.
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
# Requests per JSON-RPC batch on an endpoint whose host `JSON_RPC_BATCH_SIZE_BY_HOST` does not name (publicnode,
# Tenderly and Pocket answered 50 with no error entry, 2026-10-13); public endpoints refuse very large batches.
DEFAULT_JSON_RPC_BATCH_SIZE = 50
# Smaller batches where a host caps them, matched on the URL's host or any subdomain of it, so a keyed URL of the same
# provider added later gets the same cap (2026-10-13):
# - dRPC's free plan: "Batch requests are limited to 3 items to prevent bypassing rate limits"
#   (https://drpc.org/docs/howitworks/ratelimiting); a batch of 50 got HTTP 500 with code 31 in every entry, "Batch of
#   more than 3 requests are not allowed on free plan" (10 passed once; the documented cap is kept).
# - QuickNode's public endpoint: a batch of 50 got 30 entries of -32007 "20/second request limit reached", one of 20
#   passed; its limits are not documented in the sources checked, so 10 leaves room for a second batch in a second.
JSON_RPC_BATCH_SIZE_BY_HOST = {"drpc.org": 3, "quiknode.pro": 10}
AGGREGATE3_SELECTOR = function_signature_to_4byte_selector("aggregate3((address,bool,bytes)[])")
# Node answers to a send that mean "this exact transaction, or one at its nonce, is already in": not a failure, the
# receipt reconciliation decides what mined.
ALREADY_SUBMITTED_MARKERS = ("already known", "known transaction", "nonce too low", "already imported")
# The same bound as every other request's (REQUEST_TIMEOUT_SECONDS), here per connect, read and write.
LOG_READ_TIMEOUT_SECONDS = 30.0
# Rate limiting (2026-10-14). HTTP 429 Too Many Requests (https://www.rfc-editor.org/rfc/rfc6585#section-4) may carry
# Retry-After as seconds or an HTTP-date (https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3), and so may a 503.
HTTP_STATUS_TOO_MANY_REQUESTS = 429
HTTP_STATUS_SERVICE_UNAVAILABLE = 503
# A Retry-After further out than this is capped: the endpoint is tried again then and can set itself aside anew.
MAXIMUM_RATE_LIMIT_PAUSE_SECONDS = 600


class EvmRpcEndpoint:
    """One JSON-RPC endpoint. Every method is one request or one batch request."""

    def __init__(self, rpc_url: str) -> None:
        self.rpc_url = rpc_url
        self.json_rpc_batch_size = self.find_json_rpc_batch_size()
        self.reply_parser = EvmReplyParser()
        self.error_classifier = JsonRpcErrorClassifier()
        # No retries: a failed tick fails over to the next endpoint instead.
        self.transport = JsonRpcTransport(rpc_url)
        # eth_getLogs only: the transport raises on an HTTP error status and drops the body, and dRPC (400), publicnode
        # (403), Tenderly and QuickNode (413) put their log refusals in exactly such a body (measured 2026-10-12).
        self.log_http_client = httpx.AsyncClient(timeout=LOG_READ_TIMEOUT_SECONDS)
        # time.monotonic() before which this endpoint gets no request (module docstring).
        self.rate_limited_until = 0.0

    def find_json_rpc_batch_size(self) -> int:
        """The batch size of ``rpc_url``: ``JSON_RPC_BATCH_SIZE_BY_HOST`` for its host or a subdomain of one, else
        ``DEFAULT_JSON_RPC_BATCH_SIZE``."""
        host = (urlsplit(self.rpc_url).hostname or "").lower()
        for capped_host, batch_size in JSON_RPC_BATCH_SIZE_BY_HOST.items():
            if host == capped_host or host.endswith("." + capped_host):
                return batch_size
        return DEFAULT_JSON_RPC_BATCH_SIZE

    def is_rate_limited(self) -> bool:
        return time.monotonic() < self.rate_limited_until

    def raise_if_rate_limited(self, method: str) -> None:
        if self.is_rate_limited():
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.RATE_LIMITED, message=f"{method}: endpoint set aside after a rate limit"
            )

    def rate_limit_pause_seconds_of(self, retry_after: str | None, *, default_pause_seconds: int | None = None) -> int:
        """How long to set an endpoint aside: its ``Retry-After`` (delay seconds or an HTTP-date) within
        ``MAXIMUM_RATE_LIMIT_PAUSE_SECONDS``, else ``default_pause_seconds`` or ``DEFAULT_RATE_LIMIT_PAUSE_SECONDS``."""
        if retry_after:
            text = retry_after.strip()
            seconds: float | None = None
            # delay-seconds = 1*DIGIT, ASCII digits only (RFC 9110); nine digits are already years, past the cap.
            if text.isascii() and text.isdigit() and len(text) <= 9:
                seconds = int(text)
            else:
                try:
                    seconds = (parsedate_to_datetime(text) - datetime.now(UTC)).total_seconds()
                except (TypeError, ValueError):
                    seconds = None
            if seconds is not None:
                return max(1, min(int(seconds), MAXIMUM_RATE_LIMIT_PAUSE_SECONDS))
        return default_pause_seconds or DEFAULT_RATE_LIMIT_PAUSE_SECONDS

    def set_aside_for_rate_limit(self, *, retry_after: str | None, default_pause_seconds: int | None = None) -> None:
        pause_seconds = self.rate_limit_pause_seconds_of(retry_after, default_pause_seconds=default_pause_seconds)
        self.rate_limited_until = max(self.rate_limited_until, time.monotonic() + pause_seconds)
        logger.emit(
            EvmRpcEndpointRateLimited(endpoint_host=urlsplit(self.rpc_url).hostname or "", pause_seconds=pause_seconds),
        )

    def http_status_failure(self, description: str, *, error: httpx.HTTPStatusError) -> ConnectionError:
        """An HTTP error status as the error to raise; a 429, or a 503 with Retry-After, sets the endpoint aside
        first."""
        status_code = error.response.status_code
        # The first header when a proxy added a second one.
        retry_after = next(iter(error.response.headers.get_list("retry-after")), None)
        if status_code == HTTP_STATUS_TOO_MANY_REQUESTS or (
            status_code == HTTP_STATUS_SERVICE_UNAVAILABLE and retry_after is not None
        ):
            self.set_aside_for_rate_limit(retry_after=retry_after)
            return EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.RATE_LIMITED, message=f"{description}: HTTP {status_code}"
            )
        return EvmRpcFailureBuilder().build(
            EvmRpcFailureKind.UNAVAILABLE, message=f"{description}: {type(error).__name__}"
        )

    def result_or_set_aside(self, method: str, *, reply: object) -> object:
        try:
            return self.error_classifier.result_of(method, reply=reply)
        except ConnectionError as error:
            failure = EvmRpcFailureReader().find_failure(error)
            if failure is not None and failure.kind is EvmRpcFailureKind.RATE_LIMITED:
                self.set_aside_for_rate_limit(retry_after=None, default_pause_seconds=failure.pause_seconds)
            raise

    async def call_method(self, method: str, *, parameters: list[JsonValue]) -> object:
        self.raise_if_rate_limited(method)
        try:
            reply = await self.transport.send_request(method, parameters=parameters)
        except httpx.HTTPStatusError as error:
            raise self.http_status_failure(method, error=error) from error
        except Exception as error:  # httpx, the timeout, TLS and the JSON decoder raise their own
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message=f"{method}: {type(error).__name__}"
            ) from error
        return self.result_or_set_aside(method, reply=reply)

    async def call_method_batch(self, method: str, *, parameter_lists: Sequence[list[JsonValue]]) -> list[object]:
        """One JSON-RPC batch per ``json_rpc_batch_size`` requests of the same method; results in request order.
        Any entry's error fails the whole call (the tick retries on the next endpoint): a batch answers each entry on
        its own (Tenderly: "If a particular request fails, the batch request still returns a 200 OK HTTP status",
        https://docs.tenderly.co/node-rpc/overview), so a rate-limited entry next to good ones (QuickNode's -32007,
        2026-10-13) is never taken as data."""
        results: list[object] = []
        for chunk in batched(parameter_lists, self.json_rpc_batch_size, strict=False):
            self.raise_if_rate_limited(f"{method} batch")
            try:
                requests = self.transport.build_batch(method, parameter_lists=chunk)
                reply = await self.transport.send_batch(requests)
                replies = self.reply_parser.read_batch_replies(reply)
            except httpx.HTTPStatusError as error:
                raise self.http_status_failure(f"{method} batch", error=error) from error
            except Exception as error:  # httpx, the timeout, TLS, the JSON decoder and odd entries raise their own
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE, message=f"{method} batch: {type(error).__name__}"
                ) from error
            if replies is None:
                self.result_or_set_aside(method, reply=reply)
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE, message=f"{method} batch: reply is not a list"
                )
            if len(replies) != len(chunk):
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE,
                    message=f"{method} batch: {len(replies)} replies for {len(chunk)} requests",
                )
            matched_replies = self.reply_parser.match_batch_replies(
                replies, request_ids=[request["id"] for request in requests]
            )
            # Unmatched ones are still read in the order received: an error entry without an ``id`` says what is wrong.
            chunk_results = [self.result_or_set_aside(method, reply=entry) for entry in matched_replies or replies]
            if matched_replies is None:
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE, message=f"{method} batch: the replies do not match the requests' ids"
                )
            results.extend(chunk_results)
        return results

    async def read_chain_id(self) -> int:
        return self.reply_parser.hex_to_int(await self.call_method("eth_chainId", parameters=[]))

    async def read_block_heads(self) -> BlockHeads:
        latest, finalized = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[["latest", False], ["finalized", False]]
        )
        return BlockHeads(
            latest=self.reply_parser.parse_block_head(latest), finalized=self.reply_parser.parse_block_head(finalized)
        )

    async def read_block_heads_by_number(self, block_numbers: Sequence[int]) -> list[BlockHead]:
        replies = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[[hex(number), False] for number in block_numbers]
        )
        return [self.reply_parser.parse_block_head(reply) for reply in replies]

    async def read_blocks_with_transactions(self, block_numbers: Sequence[int]) -> list[BlockTransactions]:
        replies = await self.call_method_batch(
            "eth_getBlockByNumber", parameter_lists=[[hex(number), True] for number in block_numbers]
        )
        return [self.reply_parser.parse_block_transactions(reply) for reply in replies]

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
        return bytes.fromhex(self.reply_parser.text_of(result).removeprefix("0x"))

    async def aggregate3(self, calls: Sequence[Multicall3Call], *, block_hash: str | None) -> list[Multicall3Result]:
        """Multicall3 ``aggregate3`` in chunks of ``MULTICALL3_CHUNK_SIZE``, each pinned to ``block_hash`` (or
        ``latest``). Every call allows failure; a failed call comes back with ``succeeded`` False."""
        results: list[Multicall3Result] = []
        for chunk in batched(calls, MULTICALL3_CHUNK_SIZE, strict=False):
            call_data = AGGREGATE3_SELECTOR + encode(
                ["(address,bool,bytes)[]"], [[(call.target, True, call.call_data) for call in chunk]]
            )
            return_data = await self.call_contract(MULTICALL3_ADDRESS, call_data=call_data, block_hash=block_hash)
            try:
                (decoded,) = decode(["(bool,bytes)[]"], return_data)
            except Exception as error:  # eth_abi raises several decoding errors
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE, message="aggregate3: undecodable return"
                ) from error
            if len(decoded) != len(chunk):
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE, message="aggregate3: result count differs from call count"
                )
            results.extend(Multicall3Result(succeeded=succeeded, return_data=data) for succeeded, data in decoded)
        return results

    async def read_logs(
        self, *, addresses: Sequence[str], topics: list[JsonValue], from_block: int, to_block: int
    ) -> list[LogEntry]:
        """``eth_getLogs``. A refusal raises as ``log_range_refused`` (a narrower range may pass) or
        ``log_history_refused`` (this endpoint serves no logs that far back); see ``raise_log_query_refusal``."""
        self.raise_if_rate_limited("eth_getLogs")
        log_filter: JsonValue = {
            "address": list(addresses),
            "topics": topics,
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
        }
        try:
            response = await self.log_http_client.post(
                self.rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_getLogs", "params": [log_filter]}
            )
        except httpx.HTTPError as error:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message=f"eth_getLogs: {type(error).__name__}"
            ) from error
        if response.status_code == HTTP_STATUS_TOO_MANY_REQUESTS or (
            response.status_code == HTTP_STATUS_SERVICE_UNAVAILABLE and "retry-after" in response.headers
        ):
            self.set_aside_for_rate_limit(retry_after=response.headers.get("retry-after"))
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.RATE_LIMITED, message=f"eth_getLogs: HTTP {response.status_code}"
            )
        try:
            reply: object = response.json()
        except ValueError:
            reply = None
        if reply is None and response.status_code != HTTP_STATUS_PAYLOAD_TOO_LARGE:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message=f"eth_getLogs: HTTP {response.status_code}, no JSON-RPC reply"
            )
        try:
            self.error_classifier.raise_log_query_refusal(reply, http_status_code=response.status_code)
        except ConnectionError as error:
            failure = EvmRpcFailureReader().find_failure(error)
            if failure is not None and failure.kind is EvmRpcFailureKind.RATE_LIMITED:
                self.set_aside_for_rate_limit(
                    retry_after=response.headers.get("retry-after"), default_pause_seconds=failure.pause_seconds
                )
            raise
        if not response.is_success:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message=f"eth_getLogs: HTTP {response.status_code}"
            )
        return [
            self.reply_parser.parse_log_entry(entry)
            for entry in self.reply_parser.list_of(self.result_or_set_aside("eth_getLogs", reply=reply))
        ]

    async def read_transaction_receipts(self, transaction_hashes: Sequence[str]) -> list[TransactionReceipt | None]:
        """Receipts in request order; None for a transaction not mined (or not known) at this endpoint."""
        replies = await self.call_method_batch(
            "eth_getTransactionReceipt", parameter_lists=[[transaction_hash] for transaction_hash in transaction_hashes]
        )
        return [self.reply_parser.parse_receipt(reply) if reply is not None else None for reply in replies]

    async def read_transaction_by_hash(self, transaction_hash: str) -> MinedTransaction | PendingTransaction | None:
        """``eth_getTransactionByHash``: null when the endpoint knows no such transaction, ``blockNumber`` null while
        it is pending (https://ethereum.org/en/developers/docs/apis/json-rpc/#eth_gettransactionbyhash)."""
        reply = await self.call_method("eth_getTransactionByHash", parameters=[transaction_hash])
        if reply is None:
            return None
        if self.reply_parser.object_of(reply).get("blockNumber") is None:
            return PendingTransaction(
                transaction_hash=self.reply_parser.text_of(self.reply_parser.object_of(reply).get("hash"))
            )
        return self.reply_parser.parse_mined_transaction(reply)

    async def read_mined_transaction(self, transaction_hash: str) -> MinedTransaction | None:
        """The top-level transaction; None when this endpoint does not know it or it is not mined yet."""
        match await self.read_transaction_by_hash(transaction_hash):
            case MinedTransaction() as transaction:
                return transaction
            case PendingTransaction() | None:
                return None

    async def read_addresses_with_code(self, addresses: Sequence[str]) -> set[str]:
        """The subset of ``addresses`` that are contracts at ``latest``. An EIP-7702 delegated account is not one:
        its key still signs (``personal_sign`` included). The zero address counts as one without a read: it has no
        code, but it is a mint's ``from``, not a sender anyone can be paid back at, so its money is the owner's to
        settle like a contract's (2026-10-13)."""
        zero_addresses = {address for address in addresses if address.lower() == ZERO_ADDRESS}
        addresses_to_read = [address for address in addresses if address not in zero_addresses]
        if not addresses_to_read:
            return zero_addresses
        replies = await self.call_method_batch(
            "eth_getCode", parameter_lists=[[address, "latest"] for address in addresses_to_read]
        )
        return zero_addresses | {
            address
            for address, code in zip(addresses_to_read, replies, strict=True)
            if self.reply_parser.is_contract_code(self.reply_parser.text_of(code))
        }

    async def read_transaction_count(self, address: str, *, block_tag: str) -> int:
        return self.reply_parser.hex_to_int(
            await self.call_method("eth_getTransactionCount", parameters=[address, block_tag])
        )

    async def read_transaction_counts(self, addresses: Sequence[str], *, block_tag: str) -> list[int]:
        """Each address's ``eth_getTransactionCount`` at ``block_tag``, in one batch, in request order."""
        replies = await self.call_method_batch(
            "eth_getTransactionCount", parameter_lists=[[address, block_tag] for address in addresses]
        )
        return [self.reply_parser.hex_to_int(reply) for reply in replies]

    async def read_native_balance(self, address: str) -> int:
        return self.reply_parser.hex_to_int(await self.call_method("eth_getBalance", parameters=[address, "latest"]))

    async def read_max_priority_fee_per_gas(self) -> int:
        return self.reply_parser.hex_to_int(await self.call_method("eth_maxPriorityFeePerGas", parameters=[]))

    async def estimate_gas(self, *, sender_address: str, target_address: str, call_data: bytes, value: int) -> int:
        """Raises ``execution_reverted`` when the node says the transaction would revert."""
        return self.reply_parser.hex_to_int(
            await self.call_method(
                "eth_estimateGas",
                parameters=[
                    {"from": sender_address, "to": target_address, "data": "0x" + call_data.hex(), "value": hex(value)}
                ],
            )
        )

    async def send_raw_transaction(self, raw_transaction: bytes) -> None:
        """Broadcast; an answer meaning the transaction (or its nonce) is already in is not an error."""
        try:
            await self.call_method("eth_sendRawTransaction", parameters=["0x" + raw_transaction.hex()])
        except ConnectionError as error:
            failure = EvmRpcFailureReader().find_unavailable_failure(error)
            if failure is not None and any(marker in failure.message.lower() for marker in ALREADY_SUBMITTED_MARKERS):
                return
            raise

    async def close(self) -> None:
        await self.transport.close()
        await self.log_http_client.aclose()
