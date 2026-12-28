from enum import StrEnum, auto


class RequestErrorCode(StrEnum):
    """The ``detail`` of every 401, 429 and 503 answer, and of a request whose shape is wrong. A domain's own reasons
    are in its ``enums.py``."""

    VALIDATION_ERROR = "validation_error"
    AMOUNT_HAS_TOO_MANY_DECIMALS = "amount_has_too_many_decimals"
    # Not a positive decimal number below ``MAXIMUM_WIRE_AMOUNT``.
    AMOUNT_INVALID = "amount_invalid"
    # Two fields of which only one may be given.
    CONFLICTING_FIELDS = "conflicting_fields"
    CURSOR_INVALID = "cursor_invalid"
    TIME_RANGE_INVALID = "time_range_invalid"
    # An invoice's ``callback_url`` while the account has no webhook, whose secret signs the invoice's callbacks.
    CALLBACK_URL_NEEDS_WEBHOOK = "callback_url_needs_webhook"
    # The account webhook's URL or an invoice's ``callback_url`` is not an https:// URL with a host, at most 2048
    # characters, without spaces, user name, password or fragment.
    WEBHOOK_URL_INVALID = "webhook_url_invalid"
    WEBHOOK_URL_NOT_PUBLIC = "webhook_url_not_public"
    # The path has nothing to show.
    NOT_FOUND = "not_found"
    INTERNAL_ERROR = "internal_error"

    UNAUTHORIZED = "unauthorized"
    ACCOUNT_GONE = "account_gone"
    ACCOUNT_SESSION_EXPIRED = "account_session_expired"
    # A bearer token that is malformed, unknown or revoked. ``auto()`` is the member's name in lower case, like every
    # code here; the linter takes a string beside this name for a password.
    API_TOKEN_INVALID = auto()
    PASSKEY_ACCOUNT_GONE = "passkey_account_gone"
    # Sign-in with a credential this server does not hold (never registered, or deleted).
    PASSKEY_UNKNOWN = "passkey_unknown"

    RATE_LIMITED = "rate_limited"
    # A chain the public invoice offers already has ``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN`` unclosed public
    # invoices (PLAN.md section 9).
    PUBLIC_INVOICE_CAPACITY_REACHED = "public_invoice_capacity_reached"
    TOO_MANY_DISCORD_WEBHOOK_CHANGES = "too_many_discord_webhook_changes"
    # The session already has ``MAXIMUM_OPEN_STREAMS_PER_ACCOUNT_SESSION`` event streams open
    # (``stream_slot_store.py``).
    TOO_MANY_EVENT_STREAMS = "too_many_event_streams"
    # The client network already has ``PAY_MAXIMUM_OPEN_INVOICES_PER_IP`` unclosed invoices, or its IPv6 /48
    # ``PAY_MAXIMUM_OPEN_INVOICES_PER_IPV6_48`` (PLAN.md section 9), or the account has as many as it may.
    TOO_MANY_OPEN_INVOICES = "too_many_open_invoices"

    SERVICE_UNAVAILABLE = "service_unavailable"
    # The scanner sidecar is not set up (``PAY_MONERO_SIDECAR_URL`` empty, or no Monero chain enabled) or did not
    # answer: no wallet is checked or saved, no subaddress derived, no tip read and no txid checked until it does.
    MONERO_SIDECAR_UNAVAILABLE = "monero_sidecar_unavailable"
    # No fresh Chainlink answer (a feed is older than its maximum_price_age_seconds, the asset's or the chain's, on
    # every endpoint that answers, or unreachable).
    PRICE_UNAVAILABLE = "price_unavailable"
    SIGN_UP_SCREENING_UNAVAILABLE = "sign_up_screening_unavailable"
