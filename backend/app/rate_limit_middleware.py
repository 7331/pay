"""How many requests you may make. A valid API token is counted by its account, since a server sits
on one IP, and everyone else by network. When Redis is down everyone gets in, because this only stops abuse and must not
take the API down."""

from http import HTTPStatus
import re

from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.lifespan.dependencies import get_resources
from app.lifespan.models import APIResources
from app.payments.accounts.api_token_service import AccountAPITokenService
from app.payments.accounts.dependencies import require_account_or_api_token_access
from app.payments.accounts.service import AccountService
from app.shared.client_network import hash_client_ipv6_48_network, hash_client_network
from app.shared.configuration import COIN_LOGOS_PATH_PREFIX
from app.shared.enums import RequestErrorCode
from app.shared.path_parameters import NO_STORE_HEADERS
from app.shared.request import read_bearer_api_token, read_client_ip_address, route_depends_on


class RateLimitRequestsMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        # What an API token's per-account create budget counts, and public writes too: an account's invoice costs what a
        # public one does, and a deposit address's creation checks its destination and asks the factory.
        account_creation_paths: frozenset[str] = frozenset(
            {"/api/v1/invoices", "/api/v1/payment-links", "/api/v1/deposit-addresses", "/api/v1/schedules"}
        ),
        invoice_export_path: str = "/api/v1/invoices/export.csv",
        invoice_exports_per_window: int = 6,
    ) -> None:
        self.app = app
        self.account_creation_paths = account_creation_paths
        self.invoice_export_path = invoice_export_path
        self.invoice_exports_per_window = invoice_exports_per_window

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: PLR0917  # ASGI interface
        if (
            scope["type"] != "http"
            or scope["path"] == "/api/v1/health"
            # A page shows a dozen logos at once, and each costs one Redis read.
            or scope["path"].startswith(("/static/", COIN_LOGOS_PATH_PREFIX))
        ):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        resources = get_resources(request)
        if (account_id := await self.find_api_token_account_id(request, resources=resources)) is not None:
            budgets = self.list_api_token_budgets(request, account_id=account_id, resources=resources)
        else:
            budgets = self.list_network_budgets(request, resources=resources)
        for budget_key, limit in budgets:
            retry_after_seconds = await resources.rate_limiter.seconds_until_admitted(
                budget_key, limit=limit, window_seconds=60
            )
            if retry_after_seconds > 0:
                response = JSONResponse(
                    {"detail": RequestErrorCode.RATE_LIMITED},
                    status_code=HTTPStatus.TOO_MANY_REQUESTS,
                    headers=NO_STORE_HEADERS | {"Retry-After": str(retry_after_seconds)},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def list_api_token_budgets(
        self, request: Request, *, account_id: int, resources: APIResources
    ) -> list[tuple[str, int]]:
        """The budgets one request of an API token's account spends from, each its key and its requests per window."""
        path = request.url.path
        budgets = [(f"api_token_account:{account_id}", 120)]
        if request.method == "POST" and path in self.account_creation_paths:
            budgets.append(
                (
                    f"api_token_invoice_create:{account_id}",
                    resources.invoice_wiring.invoice_settings.api_token_invoice_creates_per_minute,
                )
            )
        if path == self.invoice_export_path:
            budgets.append((f"invoice_export_account:{account_id}", self.invoice_exports_per_window))
        return budgets

    def list_network_budgets(self, request: Request, *, resources: APIResources) -> list[tuple[str, int]]:
        """The same for the client's network, and for a public write from IPv6 its /48 too."""
        path = request.url.path
        client_ip_address = read_client_ip_address(request, trusted_proxy_addresses=resources.trusted_proxy_addresses)
        salt = resources.invoice_wiring.screening_settings.ip_hash_salt.get_secret_value()
        client_hash = hash_client_network(client_ip_address, salt=salt)
        budgets = [(f"ip:{client_hash}", 120)]
        # PUT too: the payout address change and setting the webhook are PUTs (before 2026-10-12 only POST counted, so the
        # payout change's PUT was never budgeted as a write).
        if request.method in {"POST", "PUT"} and self.is_public_write_path(path):
            budgets.append((f"public_write:{client_hash}", 10))
            if ipv6_48_hash := hash_client_ipv6_48_network(client_ip_address, salt=salt):
                budgets.append(
                    (
                        f"public_write_ipv6_48:{ipv6_48_hash}",
                        resources.invoice_wiring.invoice_settings.public_writes_per_minute_per_ipv6_48,
                    )
                )
        if path == self.invoice_export_path:
            budgets.append((f"invoice_export:{client_hash}", self.invoice_exports_per_window))
        return budgets

    def is_public_write_path(
        self,
        path: str,
        *,
        # Writes outside /public/ counted the same way: sign-up and sign-in need no session and each stores a challenge or
        # tries a credential; adding or deleting a passkey, changing the payout address, making an API token and changing
        # the webhook or the Discord webhook store one too (and a test message posts to someone else's server).
        public_write_paths: frozenset[str] = frozenset(
            {
                "/api/v1/accounts/registration-options",
                "/api/v1/accounts",
                "/api/v1/sessions/authentication-options",
                "/api/v1/sessions",
                "/api/v1/account/passkeys/addition-options",
                "/api/v1/account/passkeys/registration-options",
                "/api/v1/account/passkeys",
                "/api/v1/account/payout-address/change-options",
                "/api/v1/account/payout-address",
                "/api/v1/account/api-tokens/creation-options",
                "/api/v1/account/api-tokens",
                "/api/v1/account/webhook/change-options",
                "/api/v1/account/webhook",
                "/api/v1/account/webhook/secret-rotation",
                "/api/v1/account/webhook/test-events",
                "/api/v1/account/discord-webhook/change-options",
                "/api/v1/account/discord-webhook",
                "/api/v1/account/discord-webhook/test-messages",
                # The Monero wallet change stores a challenge and asks the sidecar (2026-10-14).
                "/api/v1/account/monero-wallet/change-options",
                "/api/v1/account/monero-wallet",
                # A passkey enrollment link's steps need no session, like sign-up, and each tries a token (2026-10-15).
                "/api/v1/passkey-enrollment-links/registration-options",
                "/api/v1/passkey-enrollment-links/passkeys",
            }
        ),
        # The id-bearing paths below are matched by the route's shape, any one path segment where the id goes, never by the id's
        # format: the route takes what its parameter coerces (pydantic's lax int takes `+5`, `5.0`, `5_0` and, URL-decoded,
        # `%205`), so a format check here would let such a spelling reach the route uncounted.
        # POST /api/v1/account/passkeys/{id}/deletion-options and /deletion: a fresh passkey check's two steps.
        account_passkey_deletion_path_pattern: re.Pattern[str] = re.compile(
            r"/api/v1/account/passkeys/[^/]+/(deletion-options|deletion)"
        ),
        # POST /api/v1/account/webhook/deliveries/{id}/resend posts to someone else's server, like a test event.
        account_webhook_resend_path_pattern: re.Pattern[str] = re.compile(
            r"/api/v1/account/webhook/deliveries/[^/]+/resend"
        ),
    ) -> bool:
        return (
            path.startswith("/api/v1/public/")
            or path in self.account_creation_paths
            or path in public_write_paths
            or account_passkey_deletion_path_pattern.fullmatch(path) is not None
            or account_webhook_resend_path_pattern.fullmatch(path) is not None
        )

    async def find_api_token_account_id(self, request: Request, *, resources: APIResources) -> int | None:
        """The account of a valid bearer token on a route that takes one, else None (no token, another route, a bad
        token, or Postgres unreachable)."""
        if (api_token := read_bearer_api_token(request)) is None:
            return None
        if not route_depends_on(request, dependency_call=require_account_or_api_token_access):
            return None
        try:
            async with resources.database.session_factory() as session, session.begin():
                account_service = AccountService(
                    session,
                    public_base_url=resources.invoice_wiring.public_base_url,
                    chains_service=resources.invoice_wiring.chains_service,
                )
                return await AccountAPITokenService(account_service).find_api_token_account_id(api_token)
        except SQLAlchemyError, OSError:
            return None
