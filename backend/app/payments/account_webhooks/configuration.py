"""Webhook settings (env ``PAY_WEBHOOK_ALLOW_PRIVATE_HOSTS``; 2026-10-12) and the fork e2e's Discord stand-in
(``PAY_E2E_DISCORD_API_BASE_URL``; 2026-10-13)."""

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.account_webhooks.models import LocalForkWebhookSwitches
from app.payments.chains.models import ChainConfiguration

# The anvil forks' chain keys (backend/chains.toml; Polygon's, and Arbitrum One's since 2026-10-14): a test-only switch is
# read only when every enabled chain is one of them (the two-chain fork stack enables both).
LOCAL_FORK_CHAIN_KEYS = frozenset({"local_fork", "local_arbitrum_fork"})


class AccountWebhookSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Off everywhere but the e2e stack, whose receiver is a container on the stack's own network: lets a webhook URL be
    # plain http and resolve to a loopback, private or other non-global address. On in production it would let any
    # account make the API POST into the host's own networks (SSRF), so it is read only through
    # ``AccountWebhookConfigurationReader``, which ignores it unless only fork chains are enabled.
    webhook_allow_private_hosts: bool = False
    # Test-only (e2e/polygon_fork_flow.py): where Discord messages go instead of https://discord.com/api, e.g.
    # http://pay-7331-e2e-webhook-receiver:8080/api. Read through ``AccountWebhookConfigurationReader`` only.
    e2e_discord_api_base_url: str = ""


class AccountWebhookConfigurationReader:
    def read_local_fork_webhook_switches(self, enabled_chains: list[ChainConfiguration]) -> LocalForkWebhookSwitches:
        """The test-only switches when only fork chains are enabled, else both off with neither variable read: private
        hosts stay refused and the stand-in can never take a real account's Discord messages in production."""
        enabled_chain_keys = {chain.key for chain in enabled_chains}
        if not enabled_chain_keys or not enabled_chain_keys <= LOCAL_FORK_CHAIN_KEYS:
            return LocalForkWebhookSwitches(allow_private_hosts=False, e2e_discord_api_base_url="")
        settings = AccountWebhookSettings()
        return LocalForkWebhookSwitches(
            allow_private_hosts=settings.webhook_allow_private_hosts,
            e2e_discord_api_base_url=settings.e2e_discord_api_base_url.rstrip("/"),
        )
