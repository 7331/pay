"""The bases of every request and response body: snake_case on the wire (PLAN.md section 7.1).

Typed log records of shared's request plumbing: the error handlers. A domain's records live in its own
``models.py``; the processes' records in ``app/models.py``.
"""

import logging
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.shared.control_character_refusal import ControlCharacterRefusal
from app.shared.enums import ApiErrorCode
from app.shared.logging import LogEvent
from app.shared.web_page_url_requirement import WebPageUrlRequirement


class ApiRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ApiResponse(BaseModel):
    # A field with a default is still always sent, so the response schema lists it as required
    # (https://docs.pydantic.dev/latest/api/config/#pydantic.config.ConfigDict.json_schema_serialization_defaults_required).
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


class ErrorResponse(ApiResponse):
    """The body of every error answer: a stable ``code`` to branch on and a message that is safe to show."""

    code: str
    message: str


class ApiRefusal(BaseModel):
    """Why the API refuses a request: what ``ErrorResponse`` answers, and what a command shows the operator."""

    model_config = ConfigDict(frozen=True)

    code: ApiErrorCode
    message: str


# A URL the pages link to, such as an invoice's return_url (2026-10-09: it took javascript: before).
WebPageUrl = Annotated[str, Field(max_length=2048), WebPageUrlRequirement()]

# No whitespace at either end, so an identifier is stored and looked up exactly as sent.
IDENTIFIER_PATTERN = r"^\S(?:.*\S)?$"

# Free text a person typed, trimmed: one line, or several. Length limits stay on each field.
SingleLineText = Annotated[str, StringConstraints(strip_whitespace=True), ControlCharacterRefusal()]
MultilineText = Annotated[
    str,
    StringConstraints(strip_whitespace=True),
    ControlCharacterRefusal(allows_tabs_and_line_breaks=True),
]
# A caller's own identifier, such as an order id: never trimmed (a lookup matches it exactly), so whitespace at either
# end is refused instead, and so are control characters.
IdentifierText = Annotated[str, Field(pattern=IDENTIFIER_PATTERN), ControlCharacterRefusal()]


class UnhandledError(LogEvent):
    level = logging.ERROR
    message = "Unhandled error"
    operation = "request_error"
    route: str


class RedisUnavailable(LogEvent):
    level = logging.WARNING
    message = "Redis unavailable during a request"
    operation = "request_error"
    route: str
