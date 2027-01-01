"""The bases of every request and response body: snake_case on the wire."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class APIRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class APIResponse(BaseModel):
    # A field with a default is still always sent, so the response schema lists it as required
    # (https://docs.pydantic.dev/latest/api/config/#pydantic.config.ConfigDict.json_schema_serialization_defaults_required).
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


# No control characters (Unicode's Cc: C0, DEL and C1). PostgreSQL text cannot hold NUL
# (https://www.postgresql.org/docs/current/datatype-character.html), and the others have no business in a label.
# constant: a body's text and key types and two query parameters check this same pattern
SINGLE_LINE_PATTERN = r"^[^\x00-\x1f\x7f-\x9f]*$"

# Free text a person typed, trimmed: one line, or several. Length limits stay on each field.
SingleLineText = Annotated[str, StringConstraints(strip_whitespace=True, pattern=SINGLE_LINE_PATTERN)]
# Tab, line feed and carriage return are the control characters this one takes.
MultilineText = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]*$")
]
# A caller's own identifier, such as an order id: never trimmed, since a lookup matches it exactly. So no control
# characters, and no whitespace at either end.
IdentifierText = Annotated[
    str, Field(pattern=r"^[^\s\x00-\x1f\x7f-\x9f](?:[^\x00-\x1f\x7f-\x9f]*[^\s\x00-\x1f\x7f-\x9f])?$")
]
