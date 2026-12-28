from enum import StrEnum, auto


class ApiErrorCode(StrEnum):
    """The ``code`` of every refusal the API answers: stable, for clients and the pages to branch on and map to their
    own copy. Its HTTP status is in ``api_refusal_builder.py``."""

    INTERNAL_ERROR = "internal_error"
    NOT_FOUND = "not_found"
    VALIDATION_ERROR = "validation_error"
    RATE_LIMITED = "rate_limited"
    SERVICE_UNAVAILABLE = "service_unavailable"
    UNAUTHORIZED = "unauthorized"
    CONFLICT = "conflict"
    FORBIDDEN = "forbidden"

    # Requests naming a chain or asset this deployment does not run.
    CHAIN_NOT_ENABLED = "chain_not_enabled"
    ASSET_NOT_SUPPORTED = "asset_not_supported"
    CHAIN_KIND_NOT_SUPPORTED = "chain_kind_not_supported"

    # No fresh Chainlink answer (a feed is older than its maximum_price_age_seconds, the asset's or the chain's, on
    # every endpoint that answers, or unreachable).
    PRICE_UNAVAILABLE = "price_unavailable"

    SIGN_UP_REFUSED = "sign_up_refused"
    SIGN_UP_SCREENING_UNAVAILABLE = "sign_up_screening_unavailable"

    # The browser's credential did not verify: wrong origin or RP id, bad signature, no user verification, ...
    PASSKEY_RESPONSE_INVALID = "passkey_response_invalid"
    # No unused, unexpired challenge of this ceremony matches the one the authenticator signed.
    PASSKEY_CHALLENGE_EXPIRED = "passkey_challenge_expired"
    PASSKEY_ALREADY_REGISTERED = "passkey_already_registered"
    USERNAME_TAKEN = "username_taken"
    # Deleting it would leave the account with no way to sign in.
    LAST_PASSKEY = "last_passkey"
    # Sign-in with a credential this server does not hold (never registered, or deleted).
    PASSKEY_UNKNOWN = "passkey_unknown"
    ACCOUNT_PASSKEY_NOT_FOUND = "account_passkey_not_found"
    ACCOUNT_SESSION_EXPIRED = "account_session_expired"
    # A cookie-authenticated request that changes something came from another origin, or named none (CSRF).
    ORIGIN_MISMATCH = "origin_mismatch"
    # A bearer token that is malformed, unknown or revoked. ``auto()`` is the member's name in lower case, like every
    # code here; the linter takes a string beside this name for a password.
    API_TOKEN_INVALID = auto()
    API_TOKEN_NOT_FOUND = auto()
    TOO_MANY_API_TOKENS = "too_many_api_tokens"
    # A fresh passkey check signed by a passkey of another account (or by none of this account's).
    PASSKEY_NOT_FOR_THIS_ACCOUNT = "passkey_not_for_this_account"
    # No enrollment link has this token: mistyped, cut short, or replaced by a newer link for the account.
    PASSKEY_ENROLLMENT_LINK_UNKNOWN = "passkey_enrollment_link_unknown"
    PASSKEY_ENROLLMENT_LINK_USED = "passkey_enrollment_link_used"
    PASSKEY_ENROLLMENT_LINK_EXPIRED = "passkey_enrollment_link_expired"
    ACCOUNT_NOT_FOUND = "account_not_found"

    # The session already has ``MAXIMUM_OPEN_STREAMS_PER_ACCOUNT_SESSION`` event streams open
    # (``stream_slot_store.py``).
    TOO_MANY_EVENT_STREAMS = "too_many_event_streams"

    # A secret rotation or test event while the account has no webhook.
    WEBHOOK_NOT_SET = "webhook_not_set"
    # A test event or resend while the receiver's 410 Gone keeps the webhook disabled; setting the URL again turns it
    # back on.
    WEBHOOK_DISABLED = "webhook_disabled"
    WEBHOOK_DELIVERY_NOT_FOUND = "webhook_delivery_not_found"
    # A test message while the account has no Discord webhook, or one Discord deleted.
    DISCORD_WEBHOOK_NOT_SET = "discord_webhook_not_set"
    # Setting a Discord webhook another account already has: Discord limits per webhook (2026-10-13).
    DISCORD_WEBHOOK_IN_USE = "discord_webhook_in_use"
    # Setting the alert reminder cadence on an account that is not the operator's: no other gets alerts.
    NOT_OPERATOR_ACCOUNT = "not_operator_account"

    # Not a standard primary address of the chain's network (checksum, length or network prefix).
    MONERO_ADDRESS_INVALID = "monero_address_invalid"
    # The private view key does not belong to the address: a ``a*G == A`` mismatch would derive subaddresses nobody can
    # spend, so payers' money would burn.
    MONERO_VIEW_KEY_MISMATCH = "monero_view_key_mismatch"
    # The address is the active wallet's already (the same address means the same view key).
    MONERO_WALLET_UNCHANGED = "monero_wallet_unchanged"
    # Another account holds (or held) this address on this chain: its minors are that account's, and a second row would
    # derive subaddresses its invoices already use.
    MONERO_ADDRESS_TAKEN = "monero_address_taken"
    # Another change of the account's Monero wallet landed at the same moment and left a different wallet active.
    MONERO_WALLET_CHANGE_CONFLICT = "monero_wallet_change_conflict"
    # XMR invoices need the account's wallet.
    MONERO_WALLET_MISSING = "monero_wallet_missing"
    # Too many subaddresses past the last one with a received output: the receiver's wallet would stop seeing the next
    # payment. Refusing beats burning (PLAN.md section 14).
    MONERO_LOOKAHEAD_EXHAUSTED = "monero_lookahead_exhausted"
    # The scanner sidecar is not set up (``PAY_MONERO_SIDECAR_URL`` empty, or no Monero chain enabled) or did not
    # answer: no wallet is checked or saved, no subaddress derived, no tip read and no txid checked until it does.
    MONERO_SIDECAR_UNAVAILABLE = "monero_sidecar_unavailable"

    # ``refresh_expired`` on an order whose expired invoice got money (a payment, late or stray money): a fresh invoice
    # could make the payer pay twice, so the account settles that one first (2026-10-21).
    INVOICE_NOT_REFRESHABLE = "invoice_not_refreshable"
    # The client network already has ``PAY_MAXIMUM_OPEN_INVOICES_PER_IP`` unclosed invoices, or its IPv6 /48
    # ``PAY_MAXIMUM_OPEN_INVOICES_PER_IPV6_48`` (PLAN.md section 9).
    TOO_MANY_OPEN_INVOICES = "too_many_open_invoices"
    # A chain the public invoice offers already has ``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN`` unclosed public
    # invoices (PLAN.md section 9).
    PUBLIC_INVOICE_CAPACITY_REACHED = "public_invoice_capacity_reached"
    # Signed out, the receiver address must be pasted: there is no default receiver (2026-10-09).
    DESTINATION_REQUIRED = "destination_required"
    DESTINATION_REFUSED = "destination_refused"
    INVOICE_NOT_FOUND = "invoice_not_found"
    # The invoice's status does not allow the action.
    INVOICE_STATE_CONFLICT = "invoice_state_conflict"
    FACTORY_NOT_DEPLOYED = "factory_not_deployed"
    # A transaction hash that cannot be recorded as stray money (not final, not into a deposit, the invoice's own coin,
    # already recorded; INC-001).
    STRAY_TRANSACTION_REFUSED = "stray_transaction_refused"

    REFUND_NOT_ALLOWED = "refund_not_allowed"
    REFUND_OFFER_NOT_FOUND = "refund_offer_not_found"
    REFUND_OFFER_USED = "refund_offer_used"
    REFUND_SIGNATURE_INVALID = "refund_signature_invalid"
    REFUND_NOT_NEEDING_OWNER = "refund_not_needing_owner"
    REFUND_PAYMENT_NOT_PROVEN = "refund_payment_not_proven"
    REFUND_UNPAID_NOT_PROVEN = "refund_unpaid_not_proven"
    REFUND_ATTEMPT_MINED = "refund_attempt_mined"

    # No key state row for that chain and address (the watcher records one for every configured key).
    OPERATOR_KEY_NOT_FOUND = "operator_key_not_found"
    # The key is not in the status the asked change starts from.
    OPERATOR_KEY_STATUS_CONFLICT = "operator_key_status_conflict"
    # A frozen key holds nonces it was handed but never used; it signs again only once they are filled.
    OPERATOR_KEY_HAS_ABANDONED_NONCES = "operator_key_has_abandoned_nonces"
    TREASURY_NOT_CONFIGURED = "treasury_not_configured"
    # The treasury Safe's owner must never be an operator key: a server key would then own the treasury.
    TREASURY_OWNER_IS_OPERATOR_KEY = "treasury_owner_is_operator_key"

    PAYMENT_LINK_NOT_FOUND = "payment_link_not_found"
    # Every slot is paid or held by an open invoice.
    SOLD_OUT = "sold_out"
    PAYMENT_LINK_CLOSED = "payment_link_closed"

    STATIC_DEPOSIT_ADDRESS_NOT_FOUND = "static_deposit_address_not_found"
    # The account holds ``PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT`` already.
    STATIC_DEPOSIT_ADDRESS_LIMIT_REACHED = "static_deposit_address_limit_reached"

    INVOICE_SCHEDULE_NOT_FOUND = "invoice_schedule_not_found"
    # Pause of a schedule that is not active, resume of one that is not paused, either on an ended one.
    INVOICE_SCHEDULE_STATE_CONFLICT = "invoice_schedule_state_conflict"
    # ``PAY_MAXIMUM_INVOICE_SCHEDULES_PER_ACCOUNT`` schedules that have not ended (active or paused).
    TOO_MANY_INVOICE_SCHEDULES = "too_many_invoice_schedules"
    # A period's order id (``<prefix>-<YYYYMMDD>``) is already another invoice's of the account: the schedule cannot
    # bill that period without answering that invoice instead. Recorded on the schedule, never answered to a request.
    ORDER_ID_TAKEN = "order_id_taken"
    # Another schedule of the account that has not ended makes order ids with this prefix: the two would make the same
    # order id on the same day, and a repeated order id answers the invoice already made.
    ORDER_ID_PREFIX_TAKEN = "order_id_prefix_taken"
