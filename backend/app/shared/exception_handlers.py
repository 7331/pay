from collections.abc import Sequence
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from redis.exceptions import RedisError
from starlette.exceptions import HTTPException

from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode
from app.shared.error_responder import ErrorResponder
from app.shared.logging import EventLogger
from app.shared.models import RedisUnavailable
from app.shared.request import RequestReader

logger = EventLogger(__name__)

# The request fields whose inner fields are named too, and how many names deep: `price.amount`, `accepted_assets.polygon`,
# `chain_settings.polygon.required_confirmations`. Any other field is named alone: what lies inside it is the caller's own
# (a metadata key) or a position in a list.
NAMED_DEPTH_BY_FIELD = {"price": 2, "accepted_assets": 2, "chain_settings": 3}
FIELD_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,31}")


class ExceptionHandlers:
    """Maps refusals, the router's own errors and Redis errors to one JSON shape; an unhandled error gets the same shape
    from ``app.unhandled_error_middleware``."""

    def __init__(self) -> None:
        self.error_responder = ErrorResponder()
        self.request_reader = RequestReader()

    def name_invalid_field(self, location: Sequence[str | int]) -> str:
        """The request's field from a validation error's ``loc``: the source (body, query, header, path), then the
        field, then whatever lies inside it."""
        if len(location) < 2:  # the source alone: the body as a whole
            return str(location[0]) if location else ""
        field = str(location[1])
        names = [field]
        for inner_part in location[2 : 1 + NAMED_DEPTH_BY_FIELD.get(field, 1)]:
            if not FIELD_NAME_PATTERN.fullmatch(str(inner_part)):
                break
            names.append(str(inner_part))
        return ".".join(names)

    def register_exception_handlers(self, app: FastAPI) -> None:
        # Starlette's, which every refusal is (``ApiRefusalBuilder``), so the router's own errors are caught too, not
        # only FastAPI's subclass
        # (https://fastapi.tiangolo.com/tutorial/handling-errors/#override-the-httpexception-error-handler): an unknown
        # API path is 404 ``not_found``, a known one with another method 405 ``method_not_allowed`` with every allowed
        # method in ``Allow``, a body that cannot be parsed 400 ``bad_request``.
        @app.exception_handler(HTTPException)
        async def handle_http_exception(request: Request, error: HTTPException) -> Response:  # noqa: PLR0917
            return self.error_responder.http_exception_response(error, request=request)

        @app.exception_handler(RequestValidationError)
        async def handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
            first_error = error.errors()[0] if error.errors() else None
            field = ""
            if first_error:
                field = self.name_invalid_field(first_error["loc"])
            return self.error_responder.api_refusal_response(
                ApiRefusalBuilder().build(
                    ApiErrorCode.VALIDATION_ERROR, message=f"{field}: invalid value" if field else "invalid request"
                )
            )

        @app.exception_handler(RedisError)
        async def handle_redis_error(request: Request, error: RedisError) -> JSONResponse:  # noqa: PLR0917
            logger.emit(RedisUnavailable(route=self.request_reader.route_template(request)), exception=error)
            return self.error_responder.api_refusal_response(
                ApiRefusalBuilder().build(
                    ApiErrorCode.SERVICE_UNAVAILABLE, message="a backing service is unavailable right now"
                )
            )
