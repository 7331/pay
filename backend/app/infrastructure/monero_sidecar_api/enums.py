"""Why a sidecar call failed. A call answers the kind alone: it never holds a key, an address or a body."""

from enum import StrEnum


class MoneroSidecarFailureKind(StrEnum):
    # No sidecar on this deployment (``PAY_MONERO_SIDECAR_URL`` empty or no Monero chain enabled).
    NOT_CONFIGURED = "not_configured"
    UNREACHABLE = "unreachable"
    # A status other than 200 or 400.
    HTTP_STATUS = "http_status"
    UNREADABLE = "unreadable"
    # ``GET /healthz`` lists no tip for the chain: the sidecar does not scan it, or no node answered yet.
    CHAIN_NOT_FOLLOWED = "chain_not_followed"
    # The sidecar answered 400: it could not parse the input at all. Its ``error`` text is not kept, as it may quote the
    # input.
    INPUT_REFUSED = "input_refused"
