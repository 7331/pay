from datetime import datetime

from pydantic import BaseModel, ConfigDict, JsonValue


class RequestFields(BaseModel):
    """The base of every JSON body and query string. A field left at None is not sent, so the API's own default
    applies."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ApiRequest(BaseModel):
    """One call to the API, ready to send."""

    model_config = ConfigDict(frozen=True)

    method: str
    # The parts of the path after ``/api/v1``, not escaped yet.
    path: tuple[str, ...]
    query: RequestFields | None = None
    body: RequestFields | None = None


class PageQuery(RequestFields):
    limit: int | None
    cursor: str | None


class ApiRefusalBody(BaseModel):
    code: str
    message: str


class WebhookBody(BaseModel):
    """The signed body of a webhook delivery; the event's id travels in a header."""

    type: str
    timestamp: datetime
    data: JsonValue
    # Only a test delivery has the key.
    is_test: bool = False
