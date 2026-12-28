"""Answers an unhandled error with our one 500 shape and stops it there. Starlette would raise it again after answering,
and uvicorn then closes the connection, which reset the next visitor's request behind the proxy. An error after the
response started still goes up, since nothing can be sent by then."""

from http import HTTPStatus

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import structlog

from app.shared.enums import RequestErrorCode
from app.shared.request import RequestReader

logger = structlog.get_logger(__name__)


class UnhandledErrorMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: PLR0917  # ASGI interface
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def send_tracking_start(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_tracking_start)
        except Exception:
            if response_started:
                raise
            logger.exception("Unhandled error", route=RequestReader().route_template(Request(scope)))
            response = JSONResponse(
                {"detail": RequestErrorCode.INTERNAL_ERROR},
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
