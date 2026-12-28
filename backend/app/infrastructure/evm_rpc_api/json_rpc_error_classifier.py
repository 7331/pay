"""What a JSON-RPC error means to a caller: a revert, a rate limit, an empty wallet or a refused log query."""

from pydantic import ConfigDict, TypeAdapter, ValidationError

from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.failure_builder import EvmRpcFailureBuilder
from app.infrastructure.evm_rpc_api.reply_parser import OBJECT_ADAPTER

REVERT_MARKERS = ("revert", "execution reverted", "invalid opcode")
INSUFFICIENT_FUNDS_MARKER = "insufficient funds"
# eth_getLogs refusals, matched in the lowercased JSON-RPC error message (measured 2026-10-12 on the endpoints
# chains.toml lists; the execution-apis spec leaves limits and their errors to each node). History first:
# publicnode's archive refusal names no range, and a narrower range never passes it.
LOG_HISTORY_REFUSAL_MARKERS = (
    "archive requests require",  # publicnode: logs past its history, 98 blocks to over 100,000 back (HTTP 403)
    "historical state is not available",  # Pocket's portal, from a pruned supplier
    # geth's PrunedHistoryError, code 4444 (go-ethereum master, core/history/historymode.go, read 2026-10-12)
    "pruned history unavailable",
)
LOG_RANGE_REFUSAL_MARKERS = (
    # dRPC's free plan, "ranges over 10000 blocks are not supported", for any range over 101 blocks (HTTP 400)
    "ranges over",
    "max allowed range",  # tenderly.rpc.polygon.community over 10,000 blocks (HTTP 413)
    "is limited to a",  # QuickNode's public endpoint, "eth_getLogs is limited to a 10,000 range" (HTTP 413)
    "exceeds the limit",  # "block span 49999 of range [...] exceeds the limit 10000" (seen from rpc.sentio.xyz)
    "range is over limit",  # "Requested range is over limit of 100" (seen from Tatum)
    "exceed maximum block range",  # publicnode, -32701 "exceed maximum block range: 10000" (2026-10-14)
    # Bor's own cap, "block range exceeds configured limit" (maticnetwork/bor develop, eth/filters/api.go, read
    # 2026-10-12), and other nodes' "block range too large". Not Bor's "invalid block range params": that is a
    # `toBlock` past the answering node's head (LOG_BEYOND_HEAD_REFUSAL_MARKERS), which no narrower range fixes.
    "block range exceeds",
    "block range too",
    "block range is too",
    "too many results",  # "too many results: the result count exceeds the limit"
    # Tenderly, "Query returned more than 3000 results" (https://docs.tenderly.co/node-rpc/overview)
    "returned more than",
    "more than 10000 results",  # dRPC caps a reply at 10,000 logs (https://drpc.org/docs/howitworks/ratelimiting)
    # dRPC's free nodes stop a request at 2 s (same page) and Pocket answered "relay timeout exceeded" (HTTP 504) on
    # 3 of 40 deep 2,000-block reads: a narrower range is quicker
    "timeout",
    "timed out",
)
# eth_getLogs refusals of a `toBlock` past the answering node's head. The spec makes that -32602 and forbids clamping
# or a partial result (https://github.com/ethereum/execution-apis, src/eth/filter.yaml, eth_getLogs, read
# 2026-10-13); the endpoints answer it in their own words, measured 2026-10-13 with `toBlock` 5 blocks past
# `eth_blockNumber`. A load-balanced endpoint answers the heads and the log read from different backends, so a read up
# to the `latest` it just reported can get one (about a third of ticks on publicnode, 2026-10-13).
LOG_BEYOND_HEAD_REFUSAL_MARKERS = (
    # Bor, -32000, for `lastBlock > head` (0xPolygon/bor develop, eth/filters/filter.go `updateChainView`): publicnode
    # and QuickNode's public endpoint
    "invalid block range params",
    # geth's errBlockRangeIntoFuture, -32602 (ethereum/go-ethereum master, eth/filters/api.go)
    "beyond current head block",
    # Tenderly's community endpoint and Pocket's portal, -32603, "block not found for eth_getLogs, requested toBlock N
    # is not available on the upstream node (latestBlock: ..., finalizedBlock: ...)"
    "is not available on the upstream node",
)
# A 413 with no JSON-RPC body is a range refusal too (Tenderly and QuickNode answer 413 to one).
HTTP_STATUS_PAYLOAD_TOO_LARGE = 413
# JSON-RPC codes: QuickNode's -32007 per-second, -32008 per-minute, -32011 method and -32029 rate limits
# (https://www.quicknode.com/docs/ethereum/error-references, which also answers HTTP 429 and asks callers to honour
# Retry-After). Not -32005: EIP-1474 calls it only "Limit exceeded", and QuickNode's references list it for a range,
# result count, batch or timeout too large, which the watcher narrows (LOG_RANGE_REFUSAL_MARKERS). dRPC's,
# publicnode's, Tenderly's and Pocket's rate-limit replies are not documented in the sources checked; a 429 from any of
# them is caught by its status.
RATE_LIMIT_ERROR_CODES = frozenset({-32007, -32008, -32011, -32029})
# A JSON-RPC rate-limit reply carries no Retry-After (the transport hands back only the body): a per-minute limit waits
# a minute; the others the default. Inside an HTTP 429 the body is lost (the transport raises on the status), so the
# default.
RATE_LIMIT_PAUSE_SECONDS_BY_ERROR_CODE = {-32008: 60}
# Without Retry-After: long enough for a per-second limit to clear and the tick to move on, short enough that a
# per-minute limit costs at most a few failed-over ticks.
DEFAULT_RATE_LIMIT_PAUSE_SECONDS = 10
INTEGER_ADAPTER = TypeAdapter(int, config=ConfigDict(strict=True))


class JsonRpcErrorClassifier:
    """Takes the ``result`` out of a JSON-RPC reply, or raises the error its ``error`` member stands for."""

    def result_of(self, method: str, *, reply: object) -> object:
        """The ``result`` of one JSON-RPC reply; an ``error`` member raises, a revert as ``execution_reverted``."""
        reply_object = self.find_object(reply)
        if reply_object is None:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message=f"{method}: reply is not an object"
            )
        error = reply_object.get("error")
        if error is None:
            return reply_object.get("result")
        error_object = self.find_object(error) or {}
        error_message = str(error_object.get("message", "")).lower()
        error_code = error_object.get("code")
        if error_code in RATE_LIMIT_ERROR_CODES:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.RATE_LIMITED,
                message=f"{method}: JSON-RPC error {error_code}: {error_message[:200]}",
                pause_seconds=self.rate_limit_pause_seconds_of(error_code),
            )
        if error_code == 3 or any(marker in error_message for marker in REVERT_MARKERS):
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.EXECUTION_REVERTED, message=f"{method}: {error_message[:200]}"
            )
        if INSUFFICIENT_FUNDS_MARKER in error_message:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.INSUFFICIENT_FUNDS, message=f"{method}: {error_message[:200]}"
            )
        raise EvmRpcFailureBuilder().build(
            EvmRpcFailureKind.UNAVAILABLE, message=f"{method}: JSON-RPC error {error_code}: {error_message[:200]}"
        )

    def raise_log_query_refusal(self, reply: object, *, http_status_code: int) -> None:
        """Raise when an ``eth_getLogs`` reply is a refusal: ``log_history_refused`` for blocks the endpoint does not
        serve, ``log_beyond_head_refused`` for a ``toBlock`` past the answering node's head, ``log_range_refused`` for a
        range or result count a narrower range may pass. Any other error raises as ``result_of`` does; a plain result
        returns."""
        reply_object = self.find_object(reply)
        error = reply_object.get("error") if reply_object is not None else None
        if error is None:
            if http_status_code == HTTP_STATUS_PAYLOAD_TOO_LARGE:
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.LOG_RANGE_REFUSED, message=f"eth_getLogs: HTTP {http_status_code}"
                )
            if reply_object is None:
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.UNAVAILABLE,
                    message=f"eth_getLogs: HTTP {http_status_code}, reply is not an object",
                )
            return
        error_object = self.find_object(error) or {}
        error_message = str(error_object.get("message", error)).lower()
        # A rate limit first: its words ("request limit reached") must never read as a range a narrower one may pass.
        if error_object.get("code") in RATE_LIMIT_ERROR_CODES:
            self.result_of("eth_getLogs", reply=reply)
        if any(marker in error_message for marker in LOG_HISTORY_REFUSAL_MARKERS):
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.LOG_HISTORY_REFUSED, message=f"eth_getLogs: {error_message[:200]}"
            )
        if any(marker in error_message for marker in LOG_BEYOND_HEAD_REFUSAL_MARKERS):
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.LOG_BEYOND_HEAD_REFUSED, message=f"eth_getLogs: {error_message[:200]}"
            )
        if http_status_code == HTTP_STATUS_PAYLOAD_TOO_LARGE or any(
            marker in error_message for marker in LOG_RANGE_REFUSAL_MARKERS
        ):
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.LOG_RANGE_REFUSED, message=f"eth_getLogs: {error_message[:200]}"
            )
        self.result_of("eth_getLogs", reply=reply)

    def find_object(self, value: object) -> dict[str, object] | None:
        try:
            return OBJECT_ADAPTER.validate_python(value)
        except ValidationError:
            return None

    def rate_limit_pause_seconds_of(self, error_code: object) -> int:
        try:
            integer_code = INTEGER_ADAPTER.validate_python(error_code)
        except ValidationError:
            return DEFAULT_RATE_LIMIT_PAUSE_SECONDS
        return RATE_LIMIT_PAUSE_SECONDS_BY_ERROR_CODE.get(integer_code, DEFAULT_RATE_LIMIT_PAUSE_SECONDS)
