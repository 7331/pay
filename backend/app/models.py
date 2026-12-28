"""The parts of the generated OpenAPI document its contract edits."""

from typing import TypedDict

# Functional syntax: ``$ref`` is not an identifier. A response is either a reference or the other keys.
OpenAPIResponse = TypedDict(
    "OpenAPIResponse",
    {
        "$ref": str,
        "description": str,
        "headers": dict[str, dict[str, object]],
        "content": dict[str, dict[str, dict[str, object]]],
    },
    total=False,
)


class OpenAPIOperation(TypedDict, total=False):
    """The parts of an operation the error contract reads and edits."""

    responses: dict[str, OpenAPIResponse]
    security: list[dict[str, list[str]]]
