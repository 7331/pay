from http import HTTPStatus

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import iter_route_contexts
from fastapi.utils import is_body_allowed_for_status_code
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.shared.errors import AppError

NO_STORE: dict[str, str] = {"Cache-Control": "no-store"}
# The code of a router error whose status the standard library does not name.
UNNAMED_HTTP_ERROR_CODE = "http_error"


class ErrorResponder:
    """Builds the one JSON shape of every error answer."""

    def app_error_response(self, error: AppError) -> JSONResponse:
        """The one error wire shape, shared by the handlers and the rate limit middleware."""
        headers = dict(NO_STORE) | dict(error.response_headers)
        if error.retry_after_seconds is not None:
            headers["Retry-After"] = str(error.retry_after_seconds)
        return JSONResponse(
            status_code=error.status, content={"code": error.code, "message": error.message}, headers=headers
        )

    def http_exception_response(self, error: StarletteHTTPException, *, request: Request) -> Response:
        headers = dict(NO_STORE) | dict(error.headers or {})
        if error.status_code == 405:
            headers["Allow"] = self.list_allowed_methods(request)
        if not is_body_allowed_for_status_code(error.status_code):
            return Response(status_code=error.status_code, headers=headers)
        content = {"code": self.name_http_error_code(error.status_code), "message": str(error.detail).lower()}
        return JSONResponse(status_code=error.status_code, content=content, headers=headers)

    def name_http_error_code(self, status_code: int) -> str:
        """``not_found`` for 404, ``method_not_allowed`` for 405, ``bad_request`` for 400: the status phrase in snake
        case."""
        try:
            return HTTPStatus(status_code).phrase.lower().replace(" ", "_").replace("-", "_")
        except ValueError:
            return UNNAMED_HTTP_ERROR_CODE

    def list_allowed_methods(self, request: Request) -> str:
        """Every method some route serves at the request's path. Starlette's 405 names only the first route that
        matched the path, and here one path is often several routes, one per method."""
        allowed_methods: set[str] = set()
        for route_context in iter_route_contexts(request.app.routes):
            path_regex = getattr(route_context, "path_regex", None)
            if path_regex is not None and route_context.methods and path_regex.match(request.url.path):
                allowed_methods.update(route_context.methods)
        return ", ".join(sorted(allowed_methods))
