from enum import StrEnum
from http import HTTPStatus

from app.shared.enums import RequestErrorCode

ERROR_SCHEMA_NAME = "Error"
ERROR_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "detail": {"type": "string", "description": "The stable code of the reason, to branch on."},
        "field": {
            "type": "string",
            "description": "Only with `validation_error`: the request's field that is wrong, such as `price.amount`.",
        },
    },
    "required": ["detail"],
}
RETRY_AFTER_HEADER_NAME = "RetryAfter"
# JSON whatever the route's own media type: an SVG or CSV route fails with the same body as every other.
ERROR_RESPONSE_CONTENT: dict[str, dict[str, dict[str, object]]] = {
    "application/json": {"schema": {"$ref": f"#/components/schemas/{ERROR_SCHEMA_NAME}"}}
}
RETRY_AFTER_HEADER: dict[str, object] = {
    "description": "Seconds to wait before trying again.",
    "schema": {"type": "integer", "minimum": 1},
}
RATE_LIMITED_HEADERS: dict[str, dict[str, object]] = {
    "Retry-After": {"$ref": f"#/components/headers/{RETRY_AFTER_HEADER_NAME}"}
}
# The codes answered with a status of their own. Any other is a 404 when its name ends in `_not_found`, else a 400.
STATUS_BY_REQUEST_ERROR_CODE: dict[StrEnum, HTTPStatus] = {
    RequestErrorCode.UNAUTHORIZED: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.ACCOUNT_GONE: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.ACCOUNT_SESSION_EXPIRED: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.API_TOKEN_INVALID: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.PASSKEY_ACCOUNT_GONE: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.PASSKEY_UNKNOWN: HTTPStatus.UNAUTHORIZED,
    RequestErrorCode.RATE_LIMITED: HTTPStatus.TOO_MANY_REQUESTS,
    RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED: HTTPStatus.TOO_MANY_REQUESTS,
    RequestErrorCode.TOO_MANY_DISCORD_WEBHOOK_CHANGES: HTTPStatus.TOO_MANY_REQUESTS,
    RequestErrorCode.TOO_MANY_EVENT_STREAMS: HTTPStatus.TOO_MANY_REQUESTS,
    RequestErrorCode.TOO_MANY_OPEN_INVOICES: HTTPStatus.TOO_MANY_REQUESTS,
    RequestErrorCode.SERVICE_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    RequestErrorCode.PRICE_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    RequestErrorCode.SIGN_UP_SCREENING_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
}


class ErrorResponseDescriber:
    """A route's ``responses=``: each error status it can answer with and the codes behind it. The components
    referenced here are installed by ``app.openapi_contract``."""

    def describe_error_responses(self, *error_codes: StrEnum) -> dict[int | str, dict[str, object]]:
        """One response per status, in status order, listing every code of that status in the order given."""
        codes_by_status: dict[int, list[StrEnum]] = {}
        for error_code in error_codes:
            other_status = HTTPStatus.NOT_FOUND if error_code.endswith("_not_found") else HTTPStatus.BAD_REQUEST
            status = STATUS_BY_REQUEST_ERROR_CODE.get(error_code, other_status)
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
