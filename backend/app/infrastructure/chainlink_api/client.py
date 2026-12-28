"""Reads Chainlink prices, every feed in one call. A node that lags shows an old price as if it were current, so a stale
answer moves on to the next node like a failed one, and so does a feed that reverts or answers nonsense. On a rollup we
read the sequencer's status in the same call and stop at once when it is down or only just back: another node may still
show the old "up" and must not overrule it (https://docs.chain.link/data-feeds/l2-sequencer-feeds)."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from eth_abi import decode
from eth_abi.exceptions import DecodingError
from eth_utils import function_signature_to_4byte_selector
import httpx
import structlog

from app.infrastructure.chainlink_api.models import FeedReading
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.models import Multicall3Call, Multicall3Result

logger = structlog.get_logger(__name__)

LATEST_ROUND_DATA_SELECTOR = function_signature_to_4byte_selector("latestRoundData()")
DECIMALS_SELECTOR = function_signature_to_4byte_selector("decimals()")
# One hour after the sequencer is back: Chainlink's own example value.
SEQUENCER_GRACE_PERIOD_SECONDS = 3600
SEQUENCER_ANSWER_UP = 0


class ChainlinkAPIClient:
    """Chainlink price feeds read over the EVM JSON-RPC client (PLAN.md section 1); no price API."""

    def __init__(self, *, rpc_client: EVMRPCClient) -> None:
        self.rpc_client = rpc_client

    async def read_feeds(
        self,
        feed_addresses: Sequence[str],
        *,
        maximum_age_seconds_by_feed: Sequence[int] | None = None,
        sequencer_uptime_feed: str | None = None,
    ) -> list[FeedReading]:
        """The latest answer of each feed, in order, all from one node, with every node tried once.
        ``maximum_age_seconds_by_feed`` has one limit per feed, since a slow feed updates daily and a fast one every 27
        seconds. When no node is fresh you get the least stale readings and decide yourself."""
        calls = [
            call
            for feed_address in feed_addresses
            for call in (
                Multicall3Call(target=feed_address, call_data=LATEST_ROUND_DATA_SELECTOR),
                Multicall3Call(target=feed_address, call_data=DECIMALS_SELECTOR),
            )
        ]
        if sequencer_uptime_feed is not None:
            calls.append(Multicall3Call(target=sequencer_uptime_feed, call_data=LATEST_ROUND_DATA_SELECTOR))
        least_overdue_readings: list[FeedReading] | None = None
        least_overdue_seconds = 0
        last_error: httpx.HTTPError | None = None
        endpoints = self.rpc_client.endpoints
        start_index = self.rpc_client.current_endpoint_index
        # One clock for the whole read, so the least-overdue pick compares endpoints alike.
        read_started_at = int(datetime.now(UTC).timestamp())
        for offset in range(len(endpoints)):
            endpoint_index = (start_index + offset) % len(endpoints)
            try:
                results = await endpoints[endpoint_index].aggregate3(calls, block_hash=None)
                sequencer_problem = (
                    self.find_sequencer_problem(results[-1], now_timestamp=read_started_at)
                    if sequencer_uptime_feed is not None
                    else None
                )
                # A sequencer that is down stops the read below, whatever this node's prices look like.
                readings = (
                    self.parse_feed_readings(feed_addresses, results=results) if sequencer_problem is None else []
                )
            except httpx.HTTPError as error:
                last_error = error
                logger.warning(
                    "A price endpoint gave no usable answer; trying the next endpoint",
                    endpoint_index=endpoint_index,
                    error=str(error),
                )
                continue
            if sequencer_problem is not None:
                logger.warning(
                    "The rollup's sequencer uptime feed refuses prices",
                    endpoint_index=endpoint_index,
                    reason=sequencer_problem,
                )
                raise httpx.RemoteProtocolError(sequencer_problem)
            if maximum_age_seconds_by_feed is None or not readings:
                self.rpc_client.move_on_to(endpoint_index, from_index=start_index)
                return readings
            overdue_seconds, age_seconds = self.measure_most_overdue_seconds(
                readings, maximum_age_seconds_by_feed=maximum_age_seconds_by_feed, now_timestamp=read_started_at
            )
            if overdue_seconds <= 0:
                self.rpc_client.move_on_to(endpoint_index, from_index=start_index)
                return readings
            logger.warning(
                "A price endpoint served a Chainlink answer older than allowed; trying the next endpoint",
                endpoint_index=endpoint_index,
                age_seconds=age_seconds,
            )
            if least_overdue_readings is None or overdue_seconds < least_overdue_seconds:
                least_overdue_readings = readings
                least_overdue_seconds = overdue_seconds
        if least_overdue_readings is not None:
            return least_overdue_readings
        raise httpx.TransportError(f"no price endpoint gave a usable answer, the last one: {last_error}")

    def find_sequencer_problem(self, sequencer_result: Multicall3Result, *, now_timestamp: int) -> str | None:
        """Why the sequencer feed's ``latestRoundData`` refuses prices; None when the sequencer is up and has been for
        more than the grace period. A feed that reverts or answers nonsense says nothing about the sequencer, so this
        raises and no price of that node is used."""
        if not sequencer_result.succeeded:
            raise httpx.RemoteProtocolError("the sequencer uptime feed reverted")
        try:
            _, answer, started_at, _, _ = decode(
                ["uint80", "int256", "uint256", "uint256", "uint80"], sequencer_result.return_data
            )
        except DecodingError as error:
            raise httpx.RemoteProtocolError("the sequencer uptime feed returned undecodable data") from error
        if answer != SEQUENCER_ANSWER_UP:
            return "the sequencer is reported down"
        if started_at == 0:
            return "the sequencer uptime feed is not initialized"
        if now_timestamp - started_at <= SEQUENCER_GRACE_PERIOD_SECONDS:
            return f"the sequencer came back {max(0, now_timestamp - started_at)} s ago, inside its grace period"
        return None

    def parse_feed_readings(
        self, feed_addresses: Sequence[str], *, results: Sequence[Multicall3Result]
    ) -> list[FeedReading]:
        """Each feed's reading out of its two results, the round and then the decimals."""
        return [
            self.parse_feed_reading(
                feed_address, round_result=results[2 * index], decimals_result=results[2 * index + 1]
            )
            for index, feed_address in enumerate(feed_addresses)
        ]

    def parse_feed_reading(
        self, feed_address: str, *, round_result: Multicall3Result, decimals_result: Multicall3Result
    ) -> FeedReading:
        if not (round_result.succeeded and decimals_result.succeeded):
            raise httpx.RemoteProtocolError(f"feed {feed_address} reverted")
        try:
            _, answer, _, updated_at, _ = decode(
                ["uint80", "int256", "uint256", "uint256", "uint80"], round_result.return_data
            )
            (decimals,) = decode(["uint8"], decimals_result.return_data)
        except Exception as error:  # eth_abi raises several decoding errors
            raise httpx.RemoteProtocolError(f"feed {feed_address} returned undecodable data") from error
        if answer <= 0:
            raise httpx.RemoteProtocolError(f"feed {feed_address} answered {answer}")
        return FeedReading(
            feed_address=feed_address, price=Decimal(answer).scaleb(-decimals), updated_at_timestamp=updated_at
        )

    def measure_most_overdue_seconds(
        self, readings: Sequence[FeedReading], *, maximum_age_seconds_by_feed: Sequence[int], now_timestamp: int
    ) -> tuple[int, int]:
        """``(seconds past its own limit, age)`` of the reading furthest past its feed's maximum age; the first is 0 or
        less when every reading is within its limit."""
        overdue_and_age = [
            (
                now_timestamp - reading.updated_at_timestamp - maximum_age_seconds,
                now_timestamp - reading.updated_at_timestamp,
            )
            for reading, maximum_age_seconds in zip(readings, maximum_age_seconds_by_feed, strict=True)
        ]
        return max(overdue_and_age)
