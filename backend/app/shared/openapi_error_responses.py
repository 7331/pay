from app.shared.api_refusal_builder import STATUS_BY_API_ERROR_CODE
from app.shared.enums import ApiErrorCode

ERROR_RESPONSE_SCHEMA_NAME = "ErrorResponse"
RETRY_AFTER_HEADER_NAME = "RetryAfter"
# JSON whatever the route's own media type: an SVG or CSV route refuses with the same error body as every other.
ERROR_RESPONSE_CONTENT: dict[str, dict[str, dict[str, object]]] = {
    "application/json": {"schema": {"$ref": f"#/components/schemas/{ERROR_RESPONSE_SCHEMA_NAME}"}}
}
RETRY_AFTER_HEADER: dict[str, object] = {
    "description": "Seconds to wait before trying again.",
    "schema": {"type": "integer", "minimum": 1},
}
RATE_LIMITED_HEADERS: dict[str, dict[str, object]] = {
    "Retry-After": {"$ref": f"#/components/headers/{RETRY_AFTER_HEADER_NAME}"}
}
RATE_LIMITED_STATUS = 429


class ErrorResponseDescriber:
    """A route's ``responses=``: each error status it can answer with and the codes behind it, from the
    codes it refuses with, so the OpenAPI document names the real refusals (404, 409, 503 ...) and never a hand-copied
    status.
    The components referenced here are installed by ``app.openapi_contract``."""

    def describe_error_responses(self, *error_codes: ApiErrorCode) -> dict[int | str, dict[str, object]]:
        """One response per status, in status order, listing every code of that status in the order given."""
        codes_by_status: dict[int, list[ApiErrorCode]] = {}
        for error_code in error_codes:
            codes_of_status = codes_by_status.setdefault(STATUS_BY_API_ERROR_CODE[error_code].value, [])
            if error_code not in codes_of_status:
                codes_of_status.append(error_code)
        error_responses: dict[int | str, dict[str, object]] = {}
        for status, codes in sorted(codes_by_status.items()):
            error_response: dict[str, object] = {
                "description": "Codes: " + ", ".join(f"`{code}`" for code in codes) + ".",
                "content": ERROR_RESPONSE_CONTENT,
            }
            if status == RATE_LIMITED_STATUS:
                error_response["headers"] = RATE_LIMITED_HEADERS
            error_responses[status] = error_response
        return error_responses
