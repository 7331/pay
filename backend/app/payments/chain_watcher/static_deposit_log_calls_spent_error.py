class StaticDepositLogCallsSpentError(Exception):
    """A slice's attribution needs more than ``STATIC_DEPOSIT_MAXIMUM_LOG_CALLS_PER_SLICE`` eth_getLogs."""
