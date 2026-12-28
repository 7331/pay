"""The bases of every request and response body: snake_case on the wire (PLAN.md section 7.1)."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.shared.web_page_url_requirement import WebPageURLRequirement


class APIRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class APIResponse(BaseModel):
    # A field with a default is still always sent, so the response schema lists it as required
    # (https://docs.pydantic.dev/latest/api/config/#pydantic.config.ConfigDict.json_schema_serialization_defaults_required).
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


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
