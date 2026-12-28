"""One log line per request, in place of uvicorn's access log. It has the route's template, never the path or query. It
is written when the response starts, so ``duration_ms`` is the time to the status line."""

import time

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import structlog

from app.shared.request import RequestReader

logger = structlog.get_logger(__name__)


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: PLR0917  # ASGI interface
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        started = time.perf_counter()

        async def send_logged(message: Message) -> None:
            if message["type"] == "http.response.start":
                logger.info(
                    "Request handled",
                    method=request.method,
                    route=RequestReader().route_template(request),
                    status=message["status"],
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
            await send(message)

        await self.app(scope, receive, send_logged)
