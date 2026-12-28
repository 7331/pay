"""``AccountAccessDependency``: the route needs a signed-in account, by passkey session cookie (PLAN.md section 7).
``OptionalAccountAccessDependency``: the signed-in account if the cookie holds a live session, else None (public
invoice creation). ``AccountSessionTokenDependency``: the cookie's token, if any. ``AccountServiceDependency``: the
request-scoped AccountService. ``AccountPreferencesServiceDependency``: the account's saved coins, confirmation counts
and support contact. ``PasskeyEnrollmentLinkServiceDependency``: the enrollment link service (2026-10-15).
``AccountPasskeyServiceDependency``: the signed-in account's own passkeys. ``AccountSessionPresenterDependency``: the
account as the session and settings routes answer it.
``AccountOrApiTokenAccessDependency``: a bearer API token or else the cookie, on the
routes an account's own server calls (invoices 2026-10-12; the CSV export, cancel, accept-partial, quantity links
and the event list 2026-10-21; static deposit addresses, PLAN.md section 17; app/rate_limit_middleware.py lists the
same routes)."""

from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr
from starlette.exceptions import HTTPException

from app.lifespan.dependencies import DatabaseSession, ResourcesDependency
from app.payments.accounts.account_passkey_service import AccountPasskeyService
from app.payments.accounts.account_session_presenter import AccountSessionPresenter
from app.payments.accounts.api_token_service import AccountApiTokenService
from app.payments.accounts.bearer_api_token_reader import BearerApiTokenReader
from app.payments.accounts.models import ACCOUNT_SESSION_COOKIE_NAME, AccountAccess, AccountApiTokenAccess
from app.payments.accounts.passkey_enrollment_link_service import PasskeyEnrollmentLinkService
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.accounts.service import AccountService
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.api_refusal_reader import ApiRefusalReader

# A session refusal (no cookie, or a dead session) on a route that takes only the session cookie. A 401 must carry a
# challenge (RFC 9110 section 15.5.2, https://www.rfc-editor.org/rfc/rfc9110#section-15.5.2); no registered scheme
# covers a cookie, so it names the ``Cookie`` scheme of the cookie authentication draft
# (https://datatracker.ietf.org/doc/html/draft-broyer-http-cookie-auth-00) with the session cookie's name.
SESSION_COOKIE_CHALLENGE = f'Cookie realm="pay-7331", cookie-name="{ACCOUNT_SESSION_COOKIE_NAME}"'
# A cookie refusal (no cookie, or a dead session) on a route that also takes an API token. A 401 must name a scheme the
# route accepts in ``WWW-Authenticate`` (RFC 9110 section 15.5.2; RFC 6750 section 3,
# https://www.rfc-editor.org/rfc/rfc6750#section-3), and a request with no bearer token gets no error code there
# (RFC 6750 section 3.1).
BEARER_CHALLENGE = "Bearer"

# Both read without refusing (auto_error=False): the dependencies below decide, with the codes they always sent. Declaring them as security schemes puts them in the OpenAPI document
# (https://fastapi.tiangolo.com/reference/security/).
account_session_cookie_scheme = APIKeyCookie(
    name=ACCOUNT_SESSION_COOKIE_NAME,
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
        chains_service=resources.chains_service,
    )


AccountServiceDependency = Annotated[AccountService, Depends(get_account_service)]


def get_account_preferences_service(
    session: DatabaseSession, *, resources: ResourcesDependency
) -> AccountPreferencesService:
    return AccountPreferencesService(session, chains_service=resources.chains_service)


AccountPreferencesServiceDependency = Annotated[AccountPreferencesService, Depends(get_account_preferences_service)]


def get_account_session_presenter(resources: ResourcesDependency) -> AccountSessionPresenter:
    return AccountSessionPresenter(chains_service=resources.chains_service)


AccountSessionPresenterDependency = Annotated[AccountSessionPresenter, Depends(get_account_session_presenter)]


def get_passkey_enrollment_link_service(
    session: DatabaseSession, *, resources: ResourcesDependency
) -> PasskeyEnrollmentLinkService:
    return PasskeyEnrollmentLinkService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.chains_service,
    )


PasskeyEnrollmentLinkServiceDependency = Annotated[
    PasskeyEnrollmentLinkService, Depends(get_passkey_enrollment_link_service)
]


def get_account_passkey_service(session: DatabaseSession, *, resources: ResourcesDependency) -> AccountPasskeyService:
    return AccountPasskeyService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.chains_service,
    )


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
    """The session cookie's account; a refusal names the cookie in ``WWW-Authenticate``."""
    try:
        return await account_service.authenticate_account(
            session_token, request_method=request.method, origin_header=request.headers.get("origin")
        )
    except HTTPException as session_refusal:
        if session_refusal.status_code != HTTPStatus.UNAUTHORIZED:
            raise
        api_refusal = ApiRefusalReader().read_api_refusal(session_refusal)
        raise ApiRefusalBuilder().build(
            api_refusal.code, message=api_refusal.message, authentication_challenge=SESSION_COOKIE_CHALLENGE
        ) from session_refusal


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


def get_account_api_token_service(
    session: DatabaseSession, *, resources: ResourcesDependency
) -> AccountApiTokenService:
    return AccountApiTokenService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.chains_service,
    )


AccountApiTokenServiceDependency = Annotated[AccountApiTokenService, Depends(get_account_api_token_service)]


async def require_account_or_api_token_access(
    request: Request,
    *,
    session_token: AccountSessionTokenDependency,
    account_service: AccountServiceDependency,
    account_api_token_service: AccountApiTokenServiceDependency,
    bearer_credentials: Annotated[HTTPAuthorizationCredentials | None, Security(api_token_bearer_scheme)],
) -> AccountAccess | AccountApiTokenAccess:
    """The routes an account's server may call: ``Authorization: Bearer pay_tok_...``
    when sent (then the token alone decides, cookie or not), else the session cookie as on every account route. A
    cookie refusal here also says ``WWW-Authenticate: Bearer``, since these routes take a bearer token."""
    if bearer_credentials is not None:
        api_token: SecretStr | None = SecretStr(bearer_credentials.credentials)
    else:
        # HTTPBearer returns None for a bare "Bearer" with no token too; that is still a bearer attempt, refused as
        # 401 api_token_invalid, never handed on to the cookie.
        api_token = BearerApiTokenReader().read_bearer_api_token(request.headers.get("authorization"))
    if api_token is not None:
        return await account_api_token_service.authenticate_api_token(api_token)
    try:
        return await account_service.authenticate_account(
            session_token, request_method=request.method, origin_header=request.headers.get("origin")
        )
    except HTTPException as cookie_refusal:
        if cookie_refusal.status_code != HTTPStatus.UNAUTHORIZED:
            raise
        api_refusal = ApiRefusalReader().read_api_refusal(cookie_refusal)
        raise ApiRefusalBuilder().build(
            api_refusal.code, message=api_refusal.message, authentication_challenge=BEARER_CHALLENGE
        ) from cookie_refusal


AccountOrApiTokenAccessDependency = Annotated[
    AccountAccess | AccountApiTokenAccess, Depends(require_account_or_api_token_access)
]
