"""Answers of a node that callers act on; anything else wrong with a call raises ``httpx2.HTTPError``."""

from enum import StrEnum


class GasEstimateProblem(StrEnum):
    """Why ``eth_estimateGas`` gave no number."""

    REVERTS = "reverts"
    # The sender cannot pay the gas and value (``insufficient funds for gas * price + value``).
    INSUFFICIENT_FUNDS = "insufficient_funds"
