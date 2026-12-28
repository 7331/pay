"""What a JSON-RPC error means to a caller: a revert, a rate limit, an empty wallet or a refused log query."""

from pydantic import JsonValue

from app.infrastructure.evm_rpc_api.enums import GasEstimateProblem
from app.infrastructure.evm_rpc_api.models import JSONRPCError

REVERT_MARKERS = ("revert", "execution reverted", "invalid opcode")
INSUFFICIENT_FUNDS_MARKER = "insufficient funds"
# eth_getLogs refusals, matched in the lowercased JSON-RPC error message (measured 2026-10-12 on the endpoints
# chains.toml lists; the execution-apis spec leaves limits and their errors to each node). History first:
# publicnode's archive refusal names no range, and a narrower range never passes it.
LOG_HISTORY_MISSING_MARKERS = (
    "archive requests require",  # publicnode: logs past its history, 98 blocks to over 100,000 back (HTTP 403)
    "historical state is not available",  # Pocket's portal, from a pruned supplier
    # geth's PrunedHistoryError, code 4444 (go-ethereum master, core/history/historymode.go, read 2026-10-12)
    "pruned history unavailable",
)
LOG_RANGE_TOO_LARGE_MARKERS = (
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
    # dRPC's free nodes stop a request at 2 s (same page) and Pocket answered "relay timeout exceeded" (HTTP 504) on
    # 3 of 40 deep 2,000-block reads: a narrower range is quicker
    "timeout",
    "timed out",
)
# A 413 with no JSON-RPC body is a range refusal too (Tenderly and QuickNode answer 413 to one).
HTTP_STATUS_PAYLOAD_TOO_LARGE = 413
# JSON-RPC codes: QuickNode's -32007 per-second, -32008 per-minute, -32011 method and -32029 rate limits
# (https://www.quicknode.com/docs/ethereum/error-references, which also answers HTTP 429 and asks callers to honour
# Retry-After). Not -32005: EIP-1474 calls it only "Limit exceeded", and QuickNode's references list it for a range,
# result count, batch or timeout too large, which the watcher narrows (LOG_RANGE_TOO_LARGE_MARKERS). dRPC's,
# publicnode's, Tenderly's and Pocket's rate-limit replies are not documented in the sources checked; a 429 from any of
# them is caught by its status.
#
# The seconds to wait after each: a JSON-RPC rate-limit reply carries no Retry-After, so a per-minute limit waits a
# minute and the others the default.
DEFAULT_RATE_LIMIT_PAUSE_SECONDS = 10
RATE_LIMIT_PAUSE_SECONDS_BY_ERROR_CODE: dict[JsonValue, int] = {
    -32007: DEFAULT_RATE_LIMIT_PAUSE_SECONDS,
    -32008: 60,
    -32011: DEFAULT_RATE_LIMIT_PAUSE_SECONDS,
    -32029: DEFAULT_RATE_LIMIT_PAUSE_SECONDS,
}


class JSONRPCErrorClassifier:
    """Tells the errors callers act on from the rest."""

    def is_insufficient_funds(self, error: JSONRPCError) -> bool:
        return INSUFFICIENT_FUNDS_MARKER in error.message

    def find_gas_estimate_problem(self, error: JSONRPCError) -> GasEstimateProblem | None:
        if error.code in RATE_LIMIT_PAUSE_SECONDS_BY_ERROR_CODE:
            return None
        if error.code == 3 or any(marker in error.message for marker in REVERT_MARKERS):
            return GasEstimateProblem.REVERTS
        return GasEstimateProblem.INSUFFICIENT_FUNDS if self.is_insufficient_funds(error) else None

    def is_log_range_too_large(self, error: JSONRPCError, *, http_status_code: int) -> bool:
        """False for a rate limit, whose words ("request limit reached") must never read as a range, and for blocks the
        endpoint does not serve, which no other range brings back."""
        if error.code in RATE_LIMIT_PAUSE_SECONDS_BY_ERROR_CODE or any(
            marker in error.message for marker in LOG_HISTORY_MISSING_MARKERS
        ):
            return False
        return http_status_code == HTTP_STATUS_PAYLOAD_TOO_LARGE or any(
            marker in error.message for marker in LOG_RANGE_TOO_LARGE_MARKERS
        )
