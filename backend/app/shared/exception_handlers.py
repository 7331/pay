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

from app.shared.enums import RequestErrorCode
from app.shared.path_params import NO_STORE_HEADERS
from app.shared.request import RequestReader

logger = structlog.get_logger(__name__)

# The request fields whose inner fields are named too, and how many names deep: `price.amount`, `accepted_assets.polygon`,
# `chain_settings.polygon.required_confirmations`. Any other field is named alone: what lies inside it is the caller's own
# (a metadata key) or a position in a list.
NAMED_DEPTH_BY_FIELD = {"price": 2, "accepted_assets": 2, "chain_settings": 3}
FIELD_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,31}")


class ExceptionHandlers:
    """Answers every error as ``{"detail": "<code>"}``; ``app.request_middleware`` does it for a crash."""

    def name_invalid_field(self, location: Sequence[str | int]) -> str:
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

    def list_allowed_methods(self, request: Request) -> str:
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

    def register_exception_handlers(self, app: FastAPI) -> None:
        # Starlette's class, so the router's own 404 and 405 come here too
        # (https://fastapi.tiangolo.com/tutorial/handling-errors/#override-the-httpexception-error-handler).
        @app.exception_handler(HTTPException)
        async def handle_http_exception(request: Request, error: HTTPException) -> JSONResponse:  # noqa: PLR0917
            headers = dict(NO_STORE_HEADERS)
            if error.headers is not None:
                headers.update(error.headers)
            match error.detail:
                case StrEnum() as code:
                    route = RequestReader().route_template(request)
                    logger.info("Request failed", route=route, status=error.status_code, code=code)
                case _:
                    # The router's own answer (a 404, a 405, an unreadable body) has a sentence and no code.
                    code = HTTPStatus(error.status_code).phrase.lower().replace(" ", "_")
            if error.status_code == HTTPStatus.METHOD_NOT_ALLOWED:
                headers["Allow"] = self.list_allowed_methods(request)
            return JSONResponse({"detail": code}, status_code=error.status_code, headers=headers)

        @app.exception_handler(RequestValidationError)
        async def handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
            first_error = error.errors()[0]
            # A body that is not JSON: its location is a character position, not a field.
            field = "body" if first_error["type"] == "json_invalid" else self.name_invalid_field(first_error["loc"])
            return JSONResponse(
                {"detail": RequestErrorCode.VALIDATION_ERROR, "field": field},
                status_code=HTTPStatus.BAD_REQUEST,
                headers=NO_STORE_HEADERS,
            )

        @app.exception_handler(RedisError)
        async def handle_redis_error(request: Request, error: RedisError) -> JSONResponse:  # noqa: PLR0917
            logger.warning(
                "Redis unavailable during a request", route=RequestReader().route_template(request), exc_info=error
            )
            return JSONResponse(
                {"detail": RequestErrorCode.SERVICE_UNAVAILABLE},
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                headers=NO_STORE_HEADERS,
            )
