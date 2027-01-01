from importlib.metadata import PackageNotFoundError, version
import re
from typing import TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, SecretStr

from pay_7331.models import RequestFields

ResponseType = TypeVar("ResponseType", bound=BaseModel)


def read_sdk_version() -> str:
    try:
        return version("pay-7331")
    except PackageNotFoundError:
        # The source was copied into another project instead of installed.
        return "unknown"


# constant: customers may import it, and it is read from the installed package once
SDK_VERSION = read_sdk_version()


class APIProtocol:
    """How the API is spoken to: the URL and headers of a request, and what an answer means. Both transports share it
    and add only the sending."""

    def __init__(
        self,
        api_token: str | SecretStr,
        *,
        base_url: str,
        timeout: float | None,
        # What a token made in Settings looks like. Checked before the token goes into a header, so that one with a stray
        # newline or space fails at once and shows up in no message.
        api_token_pattern: re.Pattern[str] = re.compile(r"pay_tok_[A-Za-z0-9_-]{43,128}"),
    ) -> None:
        match api_token:
            case SecretStr():
                self.api_token = api_token
            case _:
                self.api_token = SecretStr(api_token)
        if not api_token_pattern.fullmatch(self.api_token.get_secret_value()):
            raise ValueError("api_token must be the whole pay_tok_... token from Settings, with nothing around it")
        self.api_url = f"{base_url.rstrip('/')}/api/v1"
        self.timeout = timeout

    def build_http_request(
        self,
        method: str,
        *,
        path: tuple[str, ...],
        query: RequestFields | None,
        body: RequestFields | None,
        http_client: httpx.Client | httpx.AsyncClient,
    ) -> httpx.Request:
        """``path`` is what comes after ``/api/v1``, its parts not escaped yet."""
        headers = {
            "Authorization": f"Bearer {self.api_token.get_secret_value()}",
            "Accept": "application/json, text/csv",
            "User-Agent": f"pay-7331-python/{SDK_VERSION}",
        }
        content: str | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = body.model_dump_json(exclude_none=True)
        return http_client.build_request(
            method,
            "/".join([self.api_url, *(quote(part, safe="") for part in path)]),
            params=query.model_dump(mode="json", exclude_none=True) if query else None,
            headers=headers,
            content=content,
            # None: the caller's own client keeps the timeouts it was made with.
            timeout=self.timeout if self.timeout is not None else httpx.USE_CLIENT_DEFAULT,
        )

    def read_response(self, response: httpx.Response, *, response_model: type[ResponseType]) -> ResponseType:
        self.raise_for_status(response)
        return response_model.model_validate_json(response.content)

    def require_csv(self, response: httpx.Response) -> None:
        if (content_type := response.headers.get("content-type")) is None or not content_type.startswith("text/csv"):
            raise ValueError(f"the answer is {content_type or 'untyped'}, not CSV")

    def raise_for_status(self, response: httpx.Response) -> None:
        """Raises HTTPX's own error without your token on it. The response keeps the token in its request headers, the
        connection's stream (which the body already read replaces) and the request a redirect would make."""
        response.request.headers.pop("Authorization", None)
        response.stream = httpx.ByteStream(response.content)
        response.next_request = None
        response.raise_for_status()

    def detach_connection_error(self, error: httpx.RequestError) -> httpx.RequestError:
        """The error without its chain and traceback, whose frames hold the headers as they were sent and so the token.
        Raise it outside the ``except`` block that caught it."""
        error.__cause__ = None
        error.__context__ = None
        return error.with_traceback(None)
