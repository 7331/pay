from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from importlib.metadata import PackageNotFoundError, version
import re
from typing import TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from pay_7331.errors import (
    PayApiError,
    PayAuthenticationError,
    PayConflictError,
    PayNotFoundError,
    PayPermissionError,
    PayRateLimitedError,
    PayResponseError,
    PayServerError,
    PayTransportError,
    PayValidationError,
)
from pay_7331.transport.models import ApiRefusalBody, ApiRequest

PRODUCTION_BASE_URL = "https://pay.7331.org"
SANDBOX_BASE_URL = "https://pay-sandbox.7331.org"
# What a token made in Settings looks like. Checked before the token goes into a header, so that one with a stray
# newline or space fails at once and shows up in no message.
API_TOKEN_PATTERN = re.compile(r"pay_tok_[A-Za-z0-9_-]{43,128}")
MAXIMUM_MESSAGE_CHARACTERS = 300
ERROR_CLASS_BY_STATUS: dict[int, type[PayApiError]] = {
    400: PayValidationError,
    401: PayAuthenticationError,
    403: PayPermissionError,
    404: PayNotFoundError,
    409: PayConflictError,
    429: PayRateLimitedError,
}

try:
    SDK_VERSION = version("pay-7331")
except PackageNotFoundError:
    # The source was copied into another project instead of installed.
    SDK_VERSION = "unknown"

ResponseType = TypeVar("ResponseType", bound=BaseModel)


class ApiProtocol:
    """How the API is spoken to: the URL and headers of a request, and what an answer means. Both transports share it
    and add only the sending."""

    def __init__(self, api_token: str | SecretStr, *, base_url: str, timeout: float | None) -> None:
        match api_token:
            case SecretStr():
                self.api_token = api_token
            case _:
                self.api_token = SecretStr(api_token)
        if not API_TOKEN_PATTERN.fullmatch(self.api_token.get_secret_value()):
            raise ValueError("api_token must be the whole pay_tok_... token from Settings, with nothing around it")
        self.api_url = f"{base_url.rstrip('/')}/api/v1"
        self.timeout = timeout

    def build_http_request(
        self, api_request: ApiRequest, *, http_client: httpx.Client | httpx.AsyncClient
    ) -> httpx.Request:
        headers = {
            "Authorization": f"Bearer {self.api_token.get_secret_value()}",
            "Accept": "application/json, text/csv",
            "User-Agent": f"pay-7331-python/{SDK_VERSION}",
        }
        content: str | None = None
        if api_request.body is not None:
            headers["Content-Type"] = "application/json"
            content = api_request.body.model_dump_json(exclude_none=True)
        return http_client.build_request(
            api_request.method,
            "/".join([self.api_url, *(quote(part, safe="") for part in api_request.path)]),
            params=api_request.query.model_dump(mode="json", exclude_none=True) if api_request.query else None,
            headers=headers,
            content=content,
            # None: the caller's own client keeps the timeouts it was made with.
            timeout=self.timeout if self.timeout is not None else httpx.USE_CLIENT_DEFAULT,
        )

    def read_response(self, response: httpx.Response, *, response_model: type[ResponseType]) -> ResponseType:
        if not response.is_success:
            raise self.build_api_error(response)
        try:
            return response_model.model_validate_json(response.content)
        except ValidationError as error:
            raise PayResponseError(
                f"{self.describe_request(response.request)}: the answer does not read as {response_model.__name__}"
            ) from error

    def require_csv(self, response: httpx.Response) -> None:
        content_type = response.headers.get("content-type", "")
        if not content_type.startswith("text/csv"):
            raise PayResponseError(
                f"{self.describe_request(response.request)}: the answer is {content_type or 'untyped'}, not CSV"
            )

    def build_api_error(self, response: httpx.Response) -> PayApiError:
        """The body must have been read."""
        try:
            refusal = ApiRefusalBody.model_validate_json(response.content)
        except ValidationError:
            refusal = ApiRefusalBody(
                code="http_error", message=response.text[:MAXIMUM_MESSAGE_CHARACTERS] or response.reason_phrase
            )
        error_class = (
            PayServerError if response.is_server_error else ERROR_CLASS_BY_STATUS.get(response.status_code, PayApiError)
        )
        return error_class(
            refusal.message,
            status_code=response.status_code,
            code=refusal.code,
            retry_after_seconds=self.read_retry_after_seconds(response),
        )

    def read_retry_after_seconds(self, response: httpx.Response) -> float | None:
        """The API sends seconds; a proxy may send a date instead
        (https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3)."""
        header_value = response.headers.get("retry-after", "").strip()
        if re.fullmatch(r"[0-9]{1,10}", header_value):
            return float(header_value)
        try:
            retry_at = parsedate_to_datetime(header_value)
        except (TypeError, ValueError):
            return None
        # A date in the "-0000" zone comes back without one and is UTC.
        retry_at = retry_at if retry_at.tzinfo is not None else retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())

    def build_transport_error(self, error: httpx.RequestError, *, http_request: httpx.Request) -> PayTransportError:
        """Raise it outside the ``except`` block that caught ``error``: chained, that error would carry the request and
        its token into every log that keeps a traceback's values."""
        error_text = str(error).replace(self.api_token.get_secret_value(), "pay_tok_[redacted]")
        return PayTransportError(
            f"{self.describe_request(http_request)}: {type(error).__name__}: {error_text[:MAXIMUM_MESSAGE_CHARACTERS]}"
        )

    def describe_request(self, http_request: httpx.Request) -> str:
        return f"{http_request.method} {http_request.url.path}"
