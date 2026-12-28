"""The bases of every request and response body: snake_case on the wire."""

from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, GetCoreSchemaHandler, StringConstraints
from pydantic_core import core_schema


class APIRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class APIResponse(BaseModel):
    # A field with a default is still always sent, so the response schema lists it as required
    # (https://docs.pydantic.dev/latest/api/config/#pydantic.config.ConfigDict.json_schema_serialization_defaults_required).
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


class WebPageURLRequirement:
    """Annotates a string that must be an http(s) URL with a host: a page's link to it can never run script
    (``javascript:``, ``data:``)."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[str], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(self.require_web_page_url, schema=handler(source_type))

    def require_web_page_url(self, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise ValueError("must be an https:// or http:// URL with a host")
        return value


# A URL the pages link to, such as an invoice's return_url (2026-10-09: it took javascript: before).
WebPageURL = Annotated[str, Field(max_length=2048), WebPageURLRequirement()]

# No control characters (Unicode's Cc: C0, DEL and C1). PostgreSQL text cannot hold NUL
# (https://www.postgresql.org/docs/current/datatype-character.html), and the others have no business in a label.
SINGLE_LINE_PATTERN = r"^[^\x00-\x1f\x7f-\x9f]*$"
# The same, except tab, line feed and carriage return.
MULTILINE_PATTERN = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]*$"
# No control characters, and no whitespace at either end, so an identifier is stored and looked up exactly as sent.
IDENTIFIER_PATTERN = r"^[^\s\x00-\x1f\x7f-\x9f](?:[^\x00-\x1f\x7f-\x9f]*[^\s\x00-\x1f\x7f-\x9f])?$"

# Free text a person typed, trimmed: one line, or several. Length limits stay on each field.
SingleLineText = Annotated[str, StringConstraints(strip_whitespace=True, pattern=SINGLE_LINE_PATTERN)]
MultilineText = Annotated[str, StringConstraints(strip_whitespace=True, pattern=MULTILINE_PATTERN)]
# A caller's own identifier, such as an order id: never trimmed, since a lookup matches it exactly.
IdentifierText = Annotated[str, Field(pattern=IDENTIFIER_PATTERN)]
