"""Why a sidecar call failed and what a transaction check found."""

from enum import StrEnum


class MoneroSidecarFailureKind(StrEnum):
    """A failed call answers its kind alone: never a key, an address or a body."""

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
    INPUT_INVALID = "input_invalid"


class MoneroTransactionCheckOutcome(StrEnum):
    """What the scanner found of a transaction the payer pasted. ``confirming`` pays this invoice but is not recorded in
    a block yet, and ``other_address`` pays someone else. ``failed`` means proven bad (a double spend, or two node
    operators disagree), while ``unavailable`` means nothing was proven and the payer can try again."""

    COUNTED = "counted"
    CONFIRMING = "confirming"
    OTHER_ADDRESS = "other_address"
    NOT_FOUND = "not_found"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
