"""What the SDK raises. Catch ``PayError`` for everything, a subclass of ``PayApiError`` for one kind of refusal, or
branch on ``error.code``."""


class PayError(Exception):
    """The base of every other class here."""


class PayTransportError(PayError):
    """No answer: a timeout, a refused connection, a broken download. The request may still have reached the API, so
    repeat a create only with the ``order_id`` or ``customer_reference`` that makes it safe.

    The message names the httpx error. That error is not chained: it holds the request, and so the API token."""


class PayResponseError(PayError):
    """A success answer or a signed webhook this release cannot read: not JSON, or a field missing or of another type.
    Either something in between answered instead of the API, or this SDK is out of date."""


class PayApiError(PayError):
    """The API refused. ``code`` is its stable machine code, such as ``invoice_not_found``, and ``message`` its
    sentence. ``retry_after_seconds`` is set when the API said when to try again.

    An answer that is not the API's own, such as a proxy's HTML page, has the code ``http_error`` and the start of
    its body as ``message``."""

    def __init__(self, message: str, *, status_code: int, code: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(f"{status_code} {code}: {message}")
        self.message = message
        self.status_code = status_code
        self.code = code
        self.retry_after_seconds = retry_after_seconds


class PayValidationError(PayApiError):
    """400: a field of the request is wrong, or names a coin or network that is not offered."""


class PayAuthenticationError(PayApiError):
    """401: the API token is unknown or revoked."""


class PayPermissionError(PayApiError):
    """403: this is not allowed."""


class PayNotFoundError(PayApiError):
    """404: your account has nothing with that id."""


class PayConflictError(PayApiError):
    """409: the state of the invoice, link, schedule or account does not allow this."""


class PayRateLimitedError(PayApiError):
    """429: too many requests or too many open invoices. Wait ``retry_after_seconds``."""


class PayServerError(PayApiError):
    """5xx: the API, or something it needs, is failing."""


class WebhookVerificationError(PayError):
    """The delivery is not proven to come from pay-7331, or it is too old, or it is a test you did not accept. Answer
    400 and do nothing else with it."""
