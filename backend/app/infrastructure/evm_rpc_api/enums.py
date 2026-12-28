"""What went wrong with an EVM JSON-RPC call."""

from enum import StrEnum


class EvmRpcFailureKind(StrEnum):
    # The endpoint was unreachable, answered a JSON-RPC error or sent a reply that is not what the method returns.
    UNAVAILABLE = "unavailable"
    # The sender cannot pay the gas and value (``insufficient funds for gas * price + value``); every handler of an
    # unavailable endpoint still takes it, the settlement runner tells it apart (2026-10-09).
    INSUFFICIENT_FUNDS = "insufficient_funds"
    # ``eth_getLogs`` refused the block range or the number of results (or timed out on them): a narrower range may pass
    # on the same endpoint (2026-10-12). Every handler of an unavailable endpoint still takes it.
    LOG_RANGE_REFUSED = "log_range_refused"
    # ``eth_getLogs`` refused blocks this endpoint does not serve to a keyless caller (pruned, or archive behind a paid
    # token): no range passes here, so the watcher tick fails and the next one fails over (2026-10-12).
    LOG_HISTORY_REFUSED = "log_history_refused"
    # ``eth_getLogs`` refused a ``toBlock`` past the head of the node that answered: a load-balanced endpoint's log
    # backend can trail the one that answered the heads read by a block or two (2026-10-13). The watcher stops a read
    # above the finalized block there for the tick; anywhere else it fails the tick over like any unavailable endpoint.
    LOG_BEYOND_HEAD_REFUSED = "log_beyond_head_refused"
    # The endpoint rate limited us (HTTP 429 or a rate-limit JSON-RPC error) or is still set aside for an earlier one:
    # no request goes to it until then, and every handler of an unavailable endpoint still takes it (2026-10-14).
    RATE_LIMITED = "rate_limited"
    # The node says the call or transaction reverts (``eth_estimateGas`` or ``eth_call``).
    EXECUTION_REVERTED = "execution_reverted"
    # An endpoint serves another chain id than the configured one; startup refuses it.
    CHAIN_MISMATCH = "chain_mismatch"
