"""What a run of the fork stack can be told from outside."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class ForkStackSettings(BaseSettings):
    """``PAY_E2E_...``. The stack name and the ports let parallel runs each have their own stack; the
    defaults are the one stack a person runs."""

    model_config = SettingsConfigDict(env_prefix="PAY_E2E_")

    stack_name: str = "e2e"
    api_port: int = 18081
    anvil_port: int = 18546
    # The mixed stack's second anvil.
    anvil_arbitrum_port: int = 18547
    # ForkChains raises on anything but these: polygon; arbitrum, the same scenarios with ETH where they say POL (whole
    # coins, so "2 POL" is "2 ETH"); mixed, both forks at once with live prices, for checks that need two networks.
    fork_chain: str = "polygon"
    # What the Polygon anvil forks: drpc serves Polygon's archive state on its free tier (publicnode is pruned).
    # run_all_flows.py sets these four, so its stacks share one cache of one block.
    polygon_fork_url: str = "https://polygon.drpc.org"
    # Left out: a few blocks behind the head.
    polygon_fork_block_number: int | None = None
    # The Docker network of the cache, which the Polygon anvil then joins.
    fork_state_network: str | None = None
    # What the stack's throwaway keys follow from (StackAccounts).
    account_seed: str | None = None
    # The docs' example responses are written over the committed file instead of compared with it.
    write_docs_responses: bool = False
