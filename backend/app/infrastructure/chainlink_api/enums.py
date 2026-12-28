"""What went wrong with a Chainlink read."""

from enum import StrEnum


class ChainlinkFailureKind(StrEnum):
    # A feed could not be read, answered zero or less, or no endpoint answered.
    FEED_UNREADABLE = "feed_unreadable"
    # The rollup's sequencer is down, was down less than the grace period ago, or its uptime feed cannot say. A feed
    # failure like the other: whoever handles that one handles this one.
    SEQUENCER_UNAVAILABLE = "sequencer_unavailable"
