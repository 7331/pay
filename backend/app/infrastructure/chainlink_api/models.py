"""One feed's latest answer.

Typed log records of Chainlink feed reads.
"""

from decimal import Decimal
import logging

from pydantic import BaseModel, ConfigDict

from app.infrastructure.chainlink_api.enums import ChainlinkFailureKind
from app.shared.logging import LogEvent


class ChainlinkFailure(BaseModel):
    """What the ``ConnectionError`` of a failed read holds."""

    model_config = ConfigDict(frozen=True)

    kind: ChainlinkFailureKind
    message: str


class FeedReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    feed_address: str
    # answer / 10**decimals, exact.
    price: Decimal
    updated_at_timestamp: int


class ChainlinkEndpointStale(LogEvent):
    """An endpoint's ``latest`` answers are too old, so the read moves to the next endpoint. The endpoint is named by
    its position in the chain's list, never its URL (a configured URL may carry a key)."""

    level = logging.WARNING
    message = "A price endpoint served a Chainlink answer older than allowed; trying the next endpoint"
    operation = "price_read"
    endpoint_index: int
    age_seconds: int


class ChainlinkSequencerRefused(LogEvent):
    """An endpoint's sequencer uptime feed says prices are not to be used (down, back inside the grace period, or
    unreadable), so the read moves to the next endpoint. The endpoint is named by its position, never its URL."""

    level = logging.WARNING
    message = "The rollup's sequencer uptime feed refuses prices; trying the next endpoint"
    operation = "price_read"
    endpoint_index: int
    reason: str
