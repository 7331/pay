"""Makes the OpenAPI document say what the server really sends. FastAPI documents a 422 we never send (we answer 400
``validation_error``) and knows nothing of the sign-in and rate limit errors. The document is not served:
``python -m app.openapi_contract <path>`` writes it to a file."""

from pathlib import Path
import sys
from typing import TypedDict

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic_core import to_json

from app.payments.accounts.dependencies import find_optional_account_access
from app.payments.accounts.service import SAFE_HTTP_METHODS
from app.shared.openapi_error_responses import ERROR_RESPONSE_CONTENT, RATE_LIMITED_HEADERS
from app.shared.request import dependant_calls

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


def name_operation_after_handler(route: APIRoute) -> str:
    """The handler's own name as the operation id, so a generated client's functions read like the server's."""
    return route.name


def strip_title_keyword(schema_object: dict[str, object]) -> None:
    match schema_object.get("title"):
        case str():
            del schema_object["title"]


def strip_titles_below(node: object) -> None:
    """The walk of ``strip_schema_titles``. A ``properties`` map's keys are property names, not keywords, so a
    property called ``title`` is stepped over and kept."""
    match node:
        case dict():
            strip_title_keyword(node)
            for key, value in node.items():
                match key, value:
                    case "properties", dict():
                        for property_schema in value.values():
                            strip_titles_below(property_schema)
                    case _:
                        strip_titles_below(value)
        case list():
            for item in node:
                strip_titles_below(item)


def strip_schema_titles(openapi_schema: dict[str, object]) -> None:
    """Drops the ``title`` keyword pydantic writes on every model and field: it repeats the name it sits under and
    no generated client reads it. Only ``paths`` and ``components`` are walked, so the document's own ``info.title``
    stays."""
    for section_name in ("paths", "components"):
        strip_titles_below(openapi_schema.get(section_name))


def is_rate_limited_path(path: str) -> bool:
    """The paths ``RateLimitRequestsMiddleware`` budgets: all but the ones it lets through unbudgeted."""
    return path != "/api/v1/health" and not path.startswith("/static/")


def reference_shared_response(response_name: str) -> OpenAPIResponse:
    return {"$ref": f"#/components/responses/{response_name}"}


def find_optional_session_operations(application: FastAPI) -> frozenset[tuple[str, str]]:
    """The ``(path, method)`` of every route that depends on ``find_optional_account_access``: it works signed out
    and uses the session cookie only when one is live."""
    operations: set[tuple[str, str]] = set()
    for route_context in iter_route_contexts(application.routes):
        route = route_context.original_route
        path_format = route_context.path_format
        match route:
            case APIRoute() if (
                path_format is not None
                and route_context.methods
                and dependant_calls(route.dependant, dependency_call=find_optional_account_access)
            ):
                operations.update((path_format, method.lower()) for method in route_context.methods)
    return frozenset(operations)


def document_operation_errors(
    operation: OpenAPIOperation,
    *,
    path: str,
    method: str,
    optional_session_operations: frozenset[tuple[str, str]],
) -> None:
    """Replaces the generated 422 with the real 400 and adds the errors the auth and the rate limiter send."""
    responses = operation.setdefault("responses", {})
    if responses.pop("422", None) is not None:
        responses.setdefault("400", reference_shared_response("BadRequest"))
    if security_requirements := operation.get("security"):
        # One route may read the cookie through two dependencies; FastAPI then lists its requirement twice.
        security_requirements = [
            requirement
            for index, requirement in enumerate(security_requirements)
            if requirement not in security_requirements[:index]
        ]
        if (path, method) in optional_session_operations:
            # An empty requirement object: no credentials needed (OpenAPI 3.1, Security Requirement Object). Signed
            # out is fine here, and a dead session counts as signed out: never a 401.
            security_requirements.append({})
        else:
            responses.setdefault("401", reference_shared_response("Unauthorized"))
        # The session's Origin check runs only on methods that change something.
        if method.upper() not in SAFE_HTTP_METHODS:
            responses.setdefault("400", reference_shared_response("BadRequest"))
        operation["security"] = security_requirements
    if is_rate_limited_path(path):
        # The limiter answers any such route with ``rate_limited``; a route that lists its own 429 codes gets it added.
        if (own_rate_limited_response := responses.get("429")) is None:
            responses["429"] = reference_shared_response("RateLimited")
        elif (
            description := own_rate_limited_response.get("description")
        ) is not None and "`rate_limited`" not in description:
            own_rate_limited_response["description"] = description.removesuffix(".") + ", `rate_limited`."


def replace_event_stream_item_schemas_with_text(operation: OpenAPIOperation) -> None:
    """Describes an event stream as plain text. FastAPI writes ``itemSchema``, which exists only since OpenAPI 3.2
    (https://spec.openapis.org/oas/v3.2.0.html#media-type-object), and this document says 3.1."""
    for response in operation["responses"].values():
        match response:
            case {"content": {"text/event-stream": {"itemSchema": _} as event_stream_content}}:
                del event_stream_content["itemSchema"]
                event_stream_content["schema"] = {"type": "string"}


def install_openapi_contract(application: FastAPI) -> None:
    """Wraps ``application.openapi`` (FastAPI's documented override point,
    https://fastapi.tiangolo.com/how-to/extending-openapi/) so the generated document carries the real error
    contract. The result is cached on the application like FastAPI's own."""
    generate_default_openapi = application.openapi

    def generate_contract_openapi() -> dict[str, object]:
        if application.openapi_schema is not None:
            return application.openapi_schema
        openapi_schema = generate_default_openapi()
        components = openapi_schema.setdefault("components", {})
        component_schemas = components.setdefault("schemas", {})
        component_schemas.pop("HTTPValidationError", None)
        component_schemas.pop("ValidationError", None)
        # ``ERROR_RESPONSE_CONTENT`` and ``RATE_LIMITED_HEADERS`` refer to these two by name.
        component_schemas["Error"] = {
            "type": "object",
            "properties": {
                "detail": {"type": "string", "description": "The stable code of the reason, to branch on."},
                "field": {
                    "type": "string",
                    "description": (
                        "Only with `validation_error`: the request's field that is wrong, such as `price.amount`."
                    ),
                },
            },
            "required": ["detail"],
        }
        components.setdefault("headers", {})["RetryAfter"] = {
            "description": "Seconds to wait before trying again.",
            "schema": {"type": "integer", "minimum": 1},
        }
        shared_error_responses: dict[str, OpenAPIResponse] = {
            "BadRequest": {
                "description": (
                    "The request is not valid: `validation_error` with the `field` that is wrong, `origin_mismatch` for"
                    " a session's change sent from another origin, or the reason the request cannot be done."
                ),
                "content": ERROR_RESPONSE_CONTENT,
            },
            "Unauthorized": {
                "description": (
                    "No credentials (`unauthorized`), a session that ended (`account_session_expired`) or whose account"
                    " is gone (`account_gone`), or an API token that is unknown or revoked (`api_token_invalid`)."
                ),
                "headers": {
                    "WWW-Authenticate": {
                        "description": (
                            "The challenge: `Bearer` on the routes that take an API token, else `Cookie` naming the"
                            " session cookie."
                        ),
                        "schema": {"type": "string"},
                    }
                },
                "content": ERROR_RESPONSE_CONTENT,
            },
            "RateLimited": {
                "description": "Over a request budget; code `rate_limited`.",
                "headers": RATE_LIMITED_HEADERS,
                "content": ERROR_RESPONSE_CONTENT,
            },
        }
        components.setdefault("responses", {}).update(shared_error_responses)
        optional_session_operations = find_optional_session_operations(application)
        for path, path_item in openapi_schema["paths"].items():
            for method, operation in path_item.items():
                document_operation_errors(
                    operation, path=path, method=method, optional_session_operations=optional_session_operations
                )
                replace_event_stream_item_schemas_with_text(operation)
        strip_schema_titles(openapi_schema)
        application.openapi_schema = openapi_schema
        return openapi_schema

    application.openapi = generate_contract_openapi  # ty: ignore[invalid-assignment]  # FastAPI's override point


def sort_keys_below(node: object) -> object:
    match node:
        case dict():
            return {key: sort_keys_below(node[key]) for key in sorted(node)}
        case list():
            return [sort_keys_below(item) for item in node]
        case _:
            return node


if __name__ == "__main__":
    # Importing the app reads only the log level, so this needs no settings, database or network.
    from app.main import app

    # Sorted and indented, so two documents compare line by line.
    Path(sys.argv[1]).write_bytes(to_json(sort_keys_below(app.openapi()), indent=2, ensure_ascii=True) + b"\n")
