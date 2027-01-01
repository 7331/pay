"""The API process: ``uvicorn app.main:app``. Importing it reads only the log level; the lifespan opens everything
else, so a missing setting fails the start, not a request."""

from collections.abc import Sequence
from enum import StrEnum
from http import HTTPStatus
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import iter_route_contexts
from redis.exceptions import RedisError
from starlette.exceptions import HTTPException
import structlog

from app.lifespan.lifespan import run_lifespan
from app.openapi_contract import install_openapi_contract, name_operation_after_handler
from app.payments.account_events.router import account_events_router
from app.payments.account_webhooks.router import account_webhooks_router
from app.payments.accounts.router import accounts_router
from app.payments.chains.router import chains_router
from app.payments.invoice_schedules.router import invoice_schedules_router
from app.payments.invoices.router import invoices_router, monero_wallet_router
from app.payments.pages.revalidated_static_files import FRONTEND_BUILD_DIRECTORY, RevalidatedStaticFiles
from app.payments.pages.router import pages_router
from app.payments.payment_links.router import payment_links_router
from app.payments.price_quotes.router import price_quotes_router
from app.payments.static_deposit_addresses.router import static_deposit_addresses_router
from app.rate_limit_middleware import RateLimitRequestsMiddleware
from app.request_middleware import RequestMiddleware
from app.shared.configuration import API_PREFIX, LoggingSettings
from app.shared.enums import RequestErrorCode
from app.shared.logging_configurator import configure_logging
from app.shared.path_parameters import NO_STORE_HEADERS
from app.shared.request import route_template

logger = structlog.get_logger(__name__)

# The request fields whose inner fields are named too, and how many names deep: `price.amount`,
# `accepted_assets.polygon`, `chain_settings.polygon.required_confirmations`. Any other field is named alone: what lies
# inside it is the caller's own (a metadata key) or a position in a list.
NAMED_DEPTH_BY_FIELD = {"price": 2, "accepted_assets": 2, "chain_settings": 3}
FIELD_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,31}")


def name_invalid_field(location: Sequence[str | int]) -> str:
    """``price.amount`` for ``("body", "price", "amount")``; ``body`` for the body as a whole."""
    source, *path = map(str, location)
    if not path:
        return source
    names = path[:1]
    for name in path[1 : NAMED_DEPTH_BY_FIELD.get(path[0], 1)]:
        if not FIELD_NAME_PATTERN.fullmatch(name):
            break
        names.append(name)
    return ".".join(names)


def list_allowed_methods(request: Request) -> str:
    """Every method some route serves at the request's path. Starlette's 405 names only the first route that
    matched the path, and here one path is often several routes, one per method."""
    allowed_methods: set[str] = set()
    for route_context in iter_route_contexts(request.app.routes):
        if (
            route_context.methods
            and (path_regex := getattr(route_context, "path_regex", None)) is not None
            and path_regex.match(request.url.path)
        ):
            allowed_methods.update(route_context.methods)
    return ", ".join(sorted(allowed_methods))


def register_exception_handlers(application: FastAPI) -> None:
    """Answers every error as ``{"detail": "<code>"}``; ``app.request_middleware`` does it for a crash."""

    # Starlette's class, so the router's own 404 and 405 come here too
    # (https://fastapi.tiangolo.com/tutorial/handling-errors/#override-the-httpexception-error-handler).
    @application.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, error: HTTPException) -> JSONResponse:  # noqa: PLR0917
        headers = dict(NO_STORE_HEADERS)
        if error.headers is not None:
            headers.update(error.headers)
        match error.detail:
            case StrEnum() as code:
                route = route_template(request)
                logger.info("Request failed", route=route, status=error.status_code, code=code)
            case _:
                # The router's own answer (a 404, a 405, an unreadable body) has a sentence and no code.
                code = HTTPStatus(error.status_code).phrase.lower().replace(" ", "_")
        if error.status_code == HTTPStatus.METHOD_NOT_ALLOWED:
            headers["Allow"] = list_allowed_methods(request)
        return JSONResponse({"detail": code}, status_code=error.status_code, headers=headers)

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
        first_error = error.errors()[0]
        # A body that is not JSON: its location is a character position, not a field.
        field = "body" if first_error["type"] == "json_invalid" else name_invalid_field(first_error["loc"])
        return JSONResponse(
            {"detail": RequestErrorCode.VALIDATION_ERROR, "field": field},
            status_code=HTTPStatus.BAD_REQUEST,
            headers=NO_STORE_HEADERS,
        )

    @application.exception_handler(RedisError)
    async def handle_redis_error(request: Request, error: RedisError) -> JSONResponse:  # noqa: PLR0917
        logger.warning("Redis unavailable during a request", route=route_template(request), exc_info=error)
        return JSONResponse(
            {"detail": RequestErrorCode.SERVICE_UNAVAILABLE},
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            headers=NO_STORE_HEADERS,
        )


def build_application() -> FastAPI:
    configure_logging(LoggingSettings().log_level)
    # The OpenAPI document is not served; app/openapi_contract.py writes it out.
    application = FastAPI(
        title="pay-7331",
        lifespan=run_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        generate_unique_id_function=name_operation_after_handler,
    )

    # HEAD for uptime checkers; the server sends no body for it (2026-10-09). Left out of the OpenAPI document: one
    # handler on two methods would give two operations one id.
    @application.api_route(f"{API_PREFIX}/health", methods=["GET", "HEAD"], include_in_schema=False)
    async def read_health() -> dict[str, str]:
        """200 while the process runs; checks nothing else."""
        return {"status": "ok"}

    for domain_router in (
        invoices_router,
        monero_wallet_router,
        payment_links_router,
        static_deposit_addresses_router,
        invoice_schedules_router,
        account_events_router,
        accounts_router,
        chains_router,
        price_quotes_router,
        account_webhooks_router,
        pages_router,
    ):
        application.include_router(domain_router)
    # check_dir=False: a checkout without a build still starts; /static/ then answers 404.
    static_files = RevalidatedStaticFiles(directory=FRONTEND_BUILD_DIRECTORY, check_dir=False)
    application.mount("/static", static_files, name="static")
    # Added last runs first, so the rate limiter's answers have a request id and a log line too.
    application.add_middleware(RateLimitRequestsMiddleware)
    application.add_middleware(RequestMiddleware)
    register_exception_handlers(application)
    install_openapi_contract(application)
    return application


app = build_application()
