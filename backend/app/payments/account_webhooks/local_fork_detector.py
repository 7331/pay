from app.payments.chains.models import ChainConfiguration

# The anvil forks' chain keys (backend/chains.toml; Polygon's, and Arbitrum One's since 2026-10-14): a test-only switch is
# read only when every enabled chain is one of them (the two-chain fork stack enables both).
LOCAL_FORK_CHAIN_KEYS = frozenset({"local_fork", "local_arbitrum_fork"})


class LocalForkDetector:
    """Tells the fork e2e stack from every other deployment."""

    def only_local_fork_chains_are_enabled(self, enabled_chains: list[ChainConfiguration]) -> bool:
        """True when every enabled chain is an anvil fork (and at least one is): the only setup where the test-only
        switches are read. Production enables polygon, so they stay off there whatever the env file says."""
        enabled_chain_keys = {chain.key for chain in enabled_chains}
        return bool(enabled_chain_keys) and enabled_chain_keys <= LOCAL_FORK_CHAIN_KEYS
