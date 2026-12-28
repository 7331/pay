from http import HTTPStatus

from starlette.exceptions import HTTPException

from app.shared.enums import ApiErrorCode
from app.shared.models import ApiRefusal

# Every code's status; a code missing here fails the first refusal that names it.
STATUS_BY_API_ERROR_CODE: dict[ApiErrorCode, HTTPStatus] = {
    ApiErrorCode.INTERNAL_ERROR: HTTPStatus.INTERNAL_SERVER_ERROR,
    ApiErrorCode.NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.VALIDATION_ERROR: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.RATE_LIMITED: HTTPStatus.TOO_MANY_REQUESTS,
    ApiErrorCode.SERVICE_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    ApiErrorCode.UNAUTHORIZED: HTTPStatus.UNAUTHORIZED,
    ApiErrorCode.CONFLICT: HTTPStatus.CONFLICT,
    ApiErrorCode.FORBIDDEN: HTTPStatus.FORBIDDEN,
    ApiErrorCode.CHAIN_NOT_ENABLED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.ASSET_NOT_SUPPORTED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.CHAIN_KIND_NOT_SUPPORTED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.PRICE_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    ApiErrorCode.SIGN_UP_REFUSED: HTTPStatus.FORBIDDEN,
    ApiErrorCode.SIGN_UP_SCREENING_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    ApiErrorCode.PASSKEY_RESPONSE_INVALID: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.PASSKEY_CHALLENGE_EXPIRED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.PASSKEY_ALREADY_REGISTERED: HTTPStatus.CONFLICT,
    ApiErrorCode.USERNAME_TAKEN: HTTPStatus.CONFLICT,
    ApiErrorCode.LAST_PASSKEY: HTTPStatus.CONFLICT,
    ApiErrorCode.PASSKEY_UNKNOWN: HTTPStatus.UNAUTHORIZED,
    ApiErrorCode.ACCOUNT_PASSKEY_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.ACCOUNT_SESSION_EXPIRED: HTTPStatus.UNAUTHORIZED,
    ApiErrorCode.ORIGIN_MISMATCH: HTTPStatus.FORBIDDEN,
    ApiErrorCode.API_TOKEN_INVALID: HTTPStatus.UNAUTHORIZED,
    ApiErrorCode.API_TOKEN_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.TOO_MANY_API_TOKENS: HTTPStatus.CONFLICT,
    ApiErrorCode.PASSKEY_NOT_FOR_THIS_ACCOUNT: HTTPStatus.FORBIDDEN,
    ApiErrorCode.PASSKEY_ENROLLMENT_LINK_UNKNOWN: HTTPStatus.NOT_FOUND,
    ApiErrorCode.PASSKEY_ENROLLMENT_LINK_USED: HTTPStatus.GONE,
    ApiErrorCode.PASSKEY_ENROLLMENT_LINK_EXPIRED: HTTPStatus.GONE,
    ApiErrorCode.ACCOUNT_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.TOO_MANY_EVENT_STREAMS: HTTPStatus.TOO_MANY_REQUESTS,
    ApiErrorCode.WEBHOOK_NOT_SET: HTTPStatus.CONFLICT,
    ApiErrorCode.WEBHOOK_DISABLED: HTTPStatus.CONFLICT,
    ApiErrorCode.WEBHOOK_DELIVERY_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.DISCORD_WEBHOOK_NOT_SET: HTTPStatus.CONFLICT,
    ApiErrorCode.DISCORD_WEBHOOK_IN_USE: HTTPStatus.CONFLICT,
    ApiErrorCode.NOT_OPERATOR_ACCOUNT: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_ADDRESS_INVALID: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.MONERO_VIEW_KEY_MISMATCH: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.MONERO_WALLET_UNCHANGED: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_ADDRESS_TAKEN: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_WALLET_CHANGE_CONFLICT: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_WALLET_MISSING: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_LOOKAHEAD_EXHAUSTED: HTTPStatus.CONFLICT,
    ApiErrorCode.MONERO_SIDECAR_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    ApiErrorCode.INVOICE_NOT_REFRESHABLE: HTTPStatus.CONFLICT,
    ApiErrorCode.TOO_MANY_OPEN_INVOICES: HTTPStatus.TOO_MANY_REQUESTS,
    ApiErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED: HTTPStatus.TOO_MANY_REQUESTS,
    ApiErrorCode.DESTINATION_REQUIRED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.DESTINATION_REFUSED: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.INVOICE_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.INVOICE_STATE_CONFLICT: HTTPStatus.CONFLICT,
    ApiErrorCode.FACTORY_NOT_DEPLOYED: HTTPStatus.SERVICE_UNAVAILABLE,
    ApiErrorCode.STRAY_TRANSACTION_REFUSED: HTTPStatus.CONFLICT,
    ApiErrorCode.REFUND_NOT_ALLOWED: HTTPStatus.CONFLICT,
    ApiErrorCode.REFUND_OFFER_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.REFUND_OFFER_USED: HTTPStatus.CONFLICT,
    ApiErrorCode.REFUND_SIGNATURE_INVALID: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.REFUND_NOT_NEEDING_OWNER: HTTPStatus.CONFLICT,
    ApiErrorCode.REFUND_PAYMENT_NOT_PROVEN: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.REFUND_UNPAID_NOT_PROVEN: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.REFUND_ATTEMPT_MINED: HTTPStatus.CONFLICT,
    ApiErrorCode.OPERATOR_KEY_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.OPERATOR_KEY_STATUS_CONFLICT: HTTPStatus.CONFLICT,
    ApiErrorCode.OPERATOR_KEY_HAS_ABANDONED_NONCES: HTTPStatus.CONFLICT,
    ApiErrorCode.TREASURY_NOT_CONFIGURED: HTTPStatus.CONFLICT,
    ApiErrorCode.TREASURY_OWNER_IS_OPERATOR_KEY: HTTPStatus.BAD_REQUEST,
    ApiErrorCode.PAYMENT_LINK_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.SOLD_OUT: HTTPStatus.CONFLICT,
    ApiErrorCode.PAYMENT_LINK_CLOSED: HTTPStatus.CONFLICT,
    ApiErrorCode.STATIC_DEPOSIT_ADDRESS_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.STATIC_DEPOSIT_ADDRESS_LIMIT_REACHED: HTTPStatus.CONFLICT,
    ApiErrorCode.INVOICE_SCHEDULE_NOT_FOUND: HTTPStatus.NOT_FOUND,
    ApiErrorCode.INVOICE_SCHEDULE_STATE_CONFLICT: HTTPStatus.CONFLICT,
    ApiErrorCode.TOO_MANY_INVOICE_SCHEDULES: HTTPStatus.CONFLICT,
    ApiErrorCode.ORDER_ID_TAKEN: HTTPStatus.CONFLICT,
    ApiErrorCode.ORDER_ID_PREFIX_TAKEN: HTTPStatus.CONFLICT,
}
# The bearer token's own challenge says ``invalid_token`` (RFC 6750 section 3.1,
# https://www.rfc-editor.org/rfc/rfc6750#section-3.1).
AUTHENTICATION_CHALLENGE_BY_API_ERROR_CODE: dict[ApiErrorCode, str] = {
    ApiErrorCode.API_TOKEN_INVALID: 'Bearer error="invalid_token"',
}


class ApiRefusalBuilder:
    """The only place that makes the exception of a refusal the API answers. ``app.shared.exception_handlers`` answers
    it in the one JSON shape; ``ApiRefusalReader`` reads the refusal back wherever one is caught."""

    def build(
        self,
        code: ApiErrorCode,
        *,
        message: str | None = None,
        retry_after_seconds: int | None = None,
        authentication_challenge: str | None = None,
    ) -> HTTPException:
        """The exception to raise, with the code's status. ``message`` is safe to show; without one it is the code.
        ``authentication_challenge`` is a 401's ``WWW-Authenticate`` where the route, not the code, decides it."""
        api_refusal = ApiRefusal(code=code, message=message if message is not None else code.value)
        headers: dict[str, str] = {}
        challenge = authentication_challenge or AUTHENTICATION_CHALLENGE_BY_API_ERROR_CODE.get(code)
        if challenge is not None:
            headers["WWW-Authenticate"] = challenge
        if retry_after_seconds is not None:
            headers["Retry-After"] = str(retry_after_seconds)
        # Starlette's, not FastAPI's subclass: the watcher raises refusals too and never loads FastAPI.
        refusal = HTTPException(
            status_code=STATUS_BY_API_ERROR_CODE[code].value, detail=api_refusal.message, headers=headers or None
        )
        # Starlette's detail is text, which a traceback prints, so the refusal itself travels in ``args`` and its code
        # is a note: a log's traceback then names both.
        refusal.args = (api_refusal,)
        refusal.add_note(f"Refusal code: {code}")
        return refusal
