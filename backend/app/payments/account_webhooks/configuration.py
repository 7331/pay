"""Webhook settings (env ``PAY_WEBHOOK_ALLOW_PRIVATE_HOSTS``; 2026-10-12) and the fork e2e's Discord stand-in
(``PAY_E2E_DISCORD_API_BASE_URL``; 2026-10-13)."""

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.chains.models import ChainConfiguration
from app.payments.settlements.configuration import LOCAL_FORK_CHAIN_KEYS

WEBHOOK_DELIVERY_INTERVAL_SECONDS = 2.0
DISCORD_TEST_MESSAGE_EVENT_TYPE = "discord.test"
# An invoice callback's stored message id: the prefix and the account event's public id (unique beside the webhook's
# own row).
INVOICE_CALLBACK_MESSAGE_ID_PREFIX = "callback_"
UNEXPLAINED_RATE_LIMIT_PAUSE_SECONDS = 600.0
WEBHOOK_URL_MAXIMUM_LENGTH = 2048
# A week: a reminder rarer than that is no reminder.
OPERATOR_ALERT_REPEAT_HOURS_MAXIMUM = 168


# One request to a webhook receiver or to Discord.
ATTEMPT_TIMEOUT_SECONDS = 15.0


class AccountWebhookSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Off everywhere but the e2e stack, whose receiver is a container on the stack's own network: lets a webhook URL be
    # plain http and resolve to a loopback, private or other non-global address. On in production it would let any
    # account make the API POST into the host's own networks (SSRF), so it is read only through
    # ``read_local_fork_webhook_switches``, which ignores it unless only fork chains are enabled.
    webhook_allow_private_hosts: bool = False
    # Test-only (e2e/polygon_fork_flow.py): where Discord messages go instead of https://discord.com/api, e.g.
    # http://pay-7331-e2e-webhook-receiver:8080/api. Read through ``read_local_fork_webhook_switches`` only.
    e2e_discord_api_base_url: str = ""


def read_local_fork_webhook_switches(enabled_chains: list[ChainConfiguration]) -> AccountWebhookSettings:
    """The test-only switches when every enabled chain is a fork's (the two-chain fork stack enables both), else both
    off whatever the variables say: private hosts stay out of reach and the stand-in can never take a real account's
    Discord messages in production."""
    enabled_chain_keys = {chain.key for chain in enabled_chains}
    if not enabled_chain_keys or not enabled_chain_keys <= LOCAL_FORK_CHAIN_KEYS:
        return AccountWebhookSettings(webhook_allow_private_hosts=False, e2e_discord_api_base_url="")
    return AccountWebhookSettings()
