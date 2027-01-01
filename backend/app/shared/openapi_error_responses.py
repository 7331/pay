"""A route's ``responses=``: each error status it can answer with and the codes behind it. The components
referenced here are installed by ``app.openapi_contract``."""

from enum import StrEnum
from http import HTTPStatus

from app.shared.enums import RequestErrorCode

# JSON whatever the route's own media type: an SVG or CSV route fails with the same body as every other.
# constant: every route's own error responses and the shared ones in the OpenAPI document point at one schema
ERROR_RESPONSE_CONTENT: dict[str, dict[str, dict[str, object]]] = {
    "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}
}
# constant: a route's own 429 and the shared one in the OpenAPI document point at one header
RATE_LIMITED_HEADERS: dict[str, dict[str, object]] = {"Retry-After": {"$ref": "#/components/headers/RetryAfter"}}


def describe_error_responses(*error_codes: StrEnum) -> dict[int | str, dict[str, object]]:
    """One response per status, in status order, listing every code of that status in the order given."""
    codes_by_status: dict[int, list[StrEnum]] = {}
    for error_code in error_codes:
        match error_code:
            case (
                RequestErrorCode.UNAUTHORIZED
                | RequestErrorCode.ACCOUNT_GONE
                | RequestErrorCode.ACCOUNT_SESSION_EXPIRED
                | RequestErrorCode.API_TOKEN_INVALID
                | RequestErrorCode.PASSKEY_ACCOUNT_GONE
                | RequestErrorCode.PASSKEY_UNKNOWN
            ):
                status = HTTPStatus.UNAUTHORIZED
            case (
                RequestErrorCode.RATE_LIMITED
                | RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED
                | RequestErrorCode.TOO_MANY_DISCORD_WEBHOOK_CHANGES
                | RequestErrorCode.TOO_MANY_EVENT_STREAMS
                | RequestErrorCode.TOO_MANY_OPEN_INVOICES
            ):
                status = HTTPStatus.TOO_MANY_REQUESTS
            case (
                RequestErrorCode.SERVICE_UNAVAILABLE
                | RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE
                | RequestErrorCode.PRICE_UNAVAILABLE
                | RequestErrorCode.SIGN_UP_SCREENING_UNAVAILABLE
            ):
                status = HTTPStatus.SERVICE_UNAVAILABLE
            case _:
                status = HTTPStatus.NOT_FOUND if error_code.endswith("_not_found") else HTTPStatus.BAD_REQUEST
        codes_of_status = codes_by_status.setdefault(status.value, [])
        if error_code not in codes_of_status:
            codes_of_status.append(error_code)
    error_responses: dict[int | str, dict[str, object]] = {}
    for status, codes in sorted(codes_by_status.items()):
        error_response: dict[str, object] = {
            "description": "Codes: " + ", ".join(f"`{code}`" for code in codes) + ".",
            "content": ERROR_RESPONSE_CONTENT,
        }
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            error_response["headers"] = RATE_LIMITED_HEADERS
        error_responses[status] = error_response
    return error_responses
