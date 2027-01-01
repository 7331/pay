"""Who is asking: a signed-in account by its cookie, or on some routes an API token. A route that takes
``AccountOrAPITokenAccessDependency`` must also be in ``app/rate_limit_middleware.py``, which counts a token's requests
by account."""

from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr

from app.lifespan.dependencies import DatabaseSession, ResourcesDependency
from app.payments.accounts.account_passkey_service import AccountPasskeyService
from app.payments.accounts.api_token_service import AccountAPITokenService
from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.accounts.service import AccountService
from app.shared.request import read_bearer_api_token

# Both only read (auto_error=False): the dependencies below decide, with their own error codes. Declaring them as
# security schemes puts them in the OpenAPI document (https://fastapi.tiangolo.com/reference/security/).
account_session_cookie_scheme = APIKeyCookie(
    # `__Host-`: the browser takes it only with Secure, Path=/ and no Domain, so no subdomain can set or shadow it
    # (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#cookie_prefixes).
    name="__Host-pay_account_session",
    scheme_name="accountSession",
    description="The session cookie a passkey sign-in sets. A change also needs Origin to be this site's own.",
    auto_error=False,
)
api_token_bearer_scheme = HTTPBearer(
    scheme_name="apiToken",
    description="An account's API token (`pay_tok_...`), made in settings, for the account's own server.",
    auto_error=False,
)


def get_account_service(session: DatabaseSession, *, resources: ResourcesDependency) -> AccountService:
    return AccountService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.invoice_wiring.chains_service,
    )


AccountServiceDependency = Annotated[AccountService, Depends(get_account_service)]


def get_account_preferences_service(
    session: DatabaseSession, *, resources: ResourcesDependency
) -> AccountPreferencesService:
    return AccountPreferencesService(session, chains_service=resources.invoice_wiring.chains_service)


AccountPreferencesServiceDependency = Annotated[AccountPreferencesService, Depends(get_account_preferences_service)]


def get_account_passkey_service(account_service: AccountServiceDependency) -> AccountPasskeyService:
    return AccountPasskeyService(account_service)


AccountPasskeyServiceDependency = Annotated[AccountPasskeyService, Depends(get_account_passkey_service)]


def read_account_session_token(
    session_cookie: Annotated[str | None, Security(account_session_cookie_scheme)],
) -> SecretStr | None:
    return SecretStr(session_cookie) if session_cookie else None


AccountSessionTokenDependency = Annotated[SecretStr | None, Depends(read_account_session_token)]


async def require_account_access(
    request: Request,
    *,
    session_token: AccountSessionTokenDependency,
    account_service: AccountServiceDependency,
) -> AccountAccess:
    return await account_service.authenticate_account(
        session_token,
        request_method=request.method,
        origin_header=request.headers.get("origin"),
        # The 401 for a missing cookie or a dead session on a route that takes only the session cookie. A 401 must carry
        # a challenge (RFC 9110 section 15.5.2, https://www.rfc-editor.org/rfc/rfc9110#section-15.5.2); no registered
        # scheme covers a cookie, so it names the ``Cookie`` scheme of the cookie authentication draft
        # (https://datatracker.ietf.org/doc/html/draft-broyer-http-cookie-auth-00) with the session cookie's name.
        challenge=f'Cookie realm="Pay", cookie-name="{account_session_cookie_scheme.model.name}"',
    )


AccountAccessDependency = Annotated[AccountAccess, Depends(require_account_access)]


async def find_optional_account_access(
    request: Request,
    *,
    session_token: AccountSessionTokenDependency,
    account_service: AccountServiceDependency,
) -> AccountAccess | None:
    return await account_service.find_account_access(
        session_token, request_method=request.method, origin_header=request.headers.get("origin")
    )


OptionalAccountAccessDependency = Annotated[AccountAccess | None, Depends(find_optional_account_access)]


def get_account_api_token_service(account_service: AccountServiceDependency) -> AccountAPITokenService:
    return AccountAPITokenService(account_service)


AccountAPITokenServiceDependency = Annotated[AccountAPITokenService, Depends(get_account_api_token_service)]


async def require_account_or_api_token_access(
    request: Request,
    *,
    session_token: AccountSessionTokenDependency,
    account_service: AccountServiceDependency,
    account_api_token_service: AccountAPITokenServiceDependency,
    _bearer_credentials: Annotated[HTTPAuthorizationCredentials | None, Security(api_token_bearer_scheme)],
) -> AccountAccess | AccountAPITokenAccess:
    """The routes an account's server may call: ``Authorization: Bearer pay_tok_...`` when sent (then the token alone
    decides, cookie or not), else the session cookie as on every account route."""
    # Read here and not from HTTPBearer, which answers None for a bare "Bearer" with no token: that is still a try at
    # one, so it is 401 api_token_invalid and never handed on to the cookie.
    if (api_token := read_bearer_api_token(request)) is not None:
        return await account_api_token_service.authenticate_api_token(api_token)
    return await account_service.authenticate_account(
        session_token,
        request_method=request.method,
        origin_header=request.headers.get("origin"),
        # The 401 for a missing cookie or a dead session on a route that also takes an API token. A 401 must name a
        # scheme the route accepts in ``WWW-Authenticate`` (RFC 9110 section 15.5.2; RFC 6750 section 3,
        # https://www.rfc-editor.org/rfc/rfc6750#section-3), and a request with no bearer token gets no error code there
        # (RFC 6750 section 3.1).
        challenge="Bearer",
    )


AccountOrAPITokenAccessDependency = Annotated[
    AccountAccess | AccountAPITokenAccess, Depends(require_account_or_api_token_access)
]
