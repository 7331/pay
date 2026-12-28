"""Which Discord webhook URLs you may save (PLAN.md section 8.4). We keep only the id, the token and the thread, and
always send to ``https://discord.com/api/v10`` whatever host was typed, so nobody can point our server at another
address. A forum channel's webhook needs ``?thread_id=``, or Discord rejects every message
(https://github.com/discord/discord-api-docs/blob/main/developers/resources/webhook.mdx)."""

from http import HTTPStatus
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import HTTPException
from pydantic import SecretStr

from app.payments.account_webhooks.enums import AccountWebhookErrorCode
from app.payments.account_webhooks.models import DiscordWebhookAddress
from app.payments.account_webhooks.tables import WEBHOOK_URL_MAXIMUM_LENGTH

DISCORD_API_BASE_URL = "https://discord.com/api"
DISCORD_API_VERSION = 10
DISCORD_WEBHOOK_HOSTS = frozenset({"discord.com", "ptb.discord.com", "canary.discord.com", "discordapp.com"})
# A snowflake is a 64-bit integer written in decimal (reference.mdx, "Snowflakes"); a webhook token is URL-safe text
# (68 characters of [A-Za-z0-9_-] in the URLs Discord hands out today, 100 hex digits in older ones).
DISCORD_WEBHOOK_PATH_PATTERN = re.compile(
    r"/api(?:/v(?P<version>[0-9]{1,2}))?/webhooks/(?P<webhook_id>[0-9]{15,20})/(?P<webhook_token>[A-Za-z0-9_-]{20,200})/?"
)
DISCORD_SNOWFLAKE_PATTERN = re.compile(r"[0-9]{15,20}")
DISCORD_THREAD_ID_QUERY_PARAMETER = "thread_id"


class DiscordWebhookURLTranslator:
    """Reads the parts to keep out of a pasted Discord webhook URL and builds the URL its messages go to."""

    def read_discord_thread_id(self, query: str) -> str | None:
        """The ``thread_id`` of a pasted URL's query, the only parameter accepted (once, a snowflake); None for no query.
        Refuses anything else as ``validation_error``."""
        if not query:
            return None
        query_parameters = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
        if (
            len(query_parameters) != 1
            or query_parameters[0][0] != DISCORD_THREAD_ID_QUERY_PARAMETER
            or not DISCORD_SNOWFLAKE_PATTERN.fullmatch(query_parameters[0][1])
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            )
        return query_parameters[0][1]

    def parse_discord_webhook_url(self, discord_webhook_url: str) -> DiscordWebhookAddress:
        """The webhook's id, token and thread id (if any), or 400 ``discord_webhook_url_invalid``."""
        if len(discord_webhook_url) > WEBHOOK_URL_MAXIMUM_LENGTH:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            )
        try:
            url_parts = urlsplit(discord_webhook_url.strip())
            hostname = url_parts.hostname
            port = url_parts.port
            discord_thread_id = self.read_discord_thread_id(url_parts.query)
        except ValueError as parse_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            ) from parse_error
        path_match = DISCORD_WEBHOOK_PATH_PATTERN.fullmatch(url_parts.path)
        if (
            url_parts.scheme != "https"
            or hostname not in DISCORD_WEBHOOK_HOSTS
            or port not in {None, 443}
            or url_parts.username is not None
            or url_parts.password is not None
            or url_parts.fragment
            or path_match is None
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID
            )
        return DiscordWebhookAddress(
            discord_webhook_id=path_match.group("webhook_id"),
            discord_webhook_token=SecretStr(path_match.group("webhook_token")),
            discord_thread_id=discord_thread_id,
        )

    def build_discord_execute_webhook_url(
        self,
        discord_webhook_id: str,
        *,
        discord_webhook_token: SecretStr,
        discord_thread_id: str | None,
        api_base_url: str,
    ) -> str:
        """``{api_base_url}/v10/webhooks/{id}/{token}?wait=true`` (and ``&thread_id=`` when set): Discord answers once the message is saved (200 with
        the message, never read here) or with the error that kept it from being saved. With ``wait=false`` (its default)
        "a message that is not saved does not return an error", so a 204 would count as delivered a message nobody sees
        (https://github.com/discord/discord-api-docs/blob/main/developers/resources/webhook.mdx, Execute Webhook)."""
        query_parameters = {"wait": "true"}
        if discord_thread_id is not None:
            query_parameters[DISCORD_THREAD_ID_QUERY_PARAMETER] = discord_thread_id
        return (
            f"{api_base_url}/v{DISCORD_API_VERSION}/webhooks/{discord_webhook_id}/"
            f"{discord_webhook_token.get_secret_value()}?{urlencode(query_parameters)}"
        )
