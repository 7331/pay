"""What every request gets around its route: an id on all its log lines and in ``X-Request-ID``, one log line in place of
uvicorn's access log, and our one 500 answer when the route crashes."""

from http import HTTPStatus
import time
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import structlog

from app.shared.enums import RequestErrorCode
from app.shared.path_parameters import NO_STORE_HEADERS
from app.shared.request import route_template

logger = structlog.get_logger(__name__)


class LoggedResponseSend:
    """Wraps one HTTP request's ASGI ``send`` callback, recording when headers have gone out and logging the response."""

    def __init__(self, send: Send, *, request: Request, request_id: str) -> None:
        self.send = send
        self.request = request
        self.request_id = request_id
        self.started = time.perf_counter()
        self.response_started = False

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.response_started = True
            # Written when the response starts, so ``duration_ms`` is the time to the status line.
            logger.info(
                "Request handled",
                method=self.request.method,
                route=route_template(self.request),
                status=message["status"],
                duration_ms=round((time.perf_counter() - self.started) * 1000, 1),
            )
            message.setdefault("headers", [])
            MutableHeaders(scope=message).append("X-Request-ID", self.request_id)
        await self.send(message)


class RequestMiddleware:
    """An ``X-Request-ID`` sent to us is never read, so nobody can mix their requests into someone else's. The log line
    has the route's template, never the path or query."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: PLR0917  # ASGI interface
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        # Bound for the rest of the server's task and not only for a block, so uvicorn's own line about an error that goes
        # up below still has the id. The next request may start from this one's context: clear it first.
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(correlation_id=request_id)
        request = Request(scope)
        send_logged = LoggedResponseSend(send, request=request, request_id=request_id)
        try:
            await self.app(scope, receive, send_logged)
        except Exception:
            # Nothing can be answered any more, so the error goes up.
            if send_logged.response_started:
                raise
            logger.exception("Unhandled error", route=route_template(request))
            # Answered here and not raised again: Starlette would raise after answering, and uvicorn then closes the
            # connection, which reset the next visitor's request behind the proxy.
            response = JSONResponse(
                {"detail": RequestErrorCode.INTERNAL_ERROR},
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                headers=NO_STORE_HEADERS,
            )
            await response(scope, receive, send_logged)
