"""Closed sets of the accounts domain."""

from enum import StrEnum, auto


class ChallengePurpose(StrEnum):
    """What a stored WebAuthn challenge may answer."""

    # A new account: the challenge row carries the username, payout address and user handle asked for.
    SIGN_UP = "sign_up"
    # Another passkey for the signed-in account the challenge row names; made only once an `approve_passkey` check of
    # that account verified.
    ADD_PASSKEY = "add_passkey"
    SIGN_IN = "sign_in"
    # A fresh passkey check of the signed-in account the row names, approving the payout address the row carries.
    # The column holds 16 characters.
    CHANGE_PAYOUT_ADDRESS = "change_payout"
    # A fresh passkey check of the signed-in account the row names, approving a new API token (2026-10-12).
    CREATE_API_TOKEN = "create_api_token"  # noqa: S105  # a purpose name, not a secret
    # A fresh passkey check approving a webhook change that sets its URL or shows a new secret (2026-10-12).
    CHANGE_WEBHOOK = "change_webhook"
    # A fresh passkey check approving a new Discord webhook for the account's invoice news (2026-10-13).
    CHANGE_DISCORD_WEBHOOK = "change_discord"
    # A fresh passkey check approving a new Monero wallet (primary address and view key) for XMR invoices
    # (2026-10-14, PLAN.md section 14).
    CHANGE_MONERO_WALLET = "change_monero"
    # A new passkey for the account an operator-minted enrollment link names (account recovery, 2026-10-15); the row
    # carries the account and, in ``requested_change_digest``, the link's token hash, so it answers only that link.
    ENROLL_PASSKEY = "enroll_passkey"
    # A fresh passkey check of the signed-in account the row names, approving one more passkey: a stolen session alone
    # cannot add the thief's.
    APPROVE_ADD_PASSKEY = "approve_passkey"
    # A fresh passkey check approving the deletion of the passkey whose digest the row carries in
    # ``requested_change_digest``: a stolen session alone cannot delete the owner's passkeys and sessions.
    DELETE_PASSKEY = "delete_passkey"


class SupportContactKind(StrEnum):
    """What an account's support contact is, and so how a payer page links it."""

    EMAIL = "email"
    TELEGRAM = "telegram"
    URL = "url"


class AccountErrorCode(StrEnum):
    """Why a request about an account fails: the answer's ``detail``."""

    ACCOUNT_PASSKEY_NOT_FOUND = "account_passkey_not_found"
    API_TOKEN_NOT_FOUND = auto()
    # Deleting it would leave the account with no way to sign in.
    LAST_PASSKEY = "last_passkey"
    # A cookie-authenticated request that changes something came from another origin, or named none (CSRF).
    ORIGIN_MISMATCH = "origin_mismatch"
    PASSKEY_ALREADY_REGISTERED = "passkey_already_registered"
    # No unused, unexpired challenge of this ceremony matches the one the authenticator signed.
    PASSKEY_CHALLENGE_EXPIRED = "passkey_challenge_expired"
    PASSKEY_ENROLLMENT_LINK_EXPIRED = "passkey_enrollment_link_expired"
    # No enrollment link has this token (mistyped, cut short, or replaced by a newer one), or its account is gone.
    PASSKEY_ENROLLMENT_LINK_NOT_FOUND = "passkey_enrollment_link_not_found"
    PASSKEY_ENROLLMENT_LINK_USED = "passkey_enrollment_link_used"
    # A fresh passkey check signed by a passkey of another account (or by none of this account's).
    PASSKEY_NOT_FOR_THIS_ACCOUNT = "passkey_not_for_this_account"
    # The browser's credential did not verify: wrong origin or RP id, bad signature, no user verification, ...
    PASSKEY_RESPONSE_INVALID = "passkey_response_invalid"
    # Not a 0x address money can be sent to.
    PAYOUT_ADDRESS_INVALID = "payout_address_invalid"
    PAYOUT_ADDRESS_IS_DEPOSIT_ADDRESS = "payout_address_is_deposit_address"
    PAYOUT_ADDRESS_UNCHANGED = "payout_address_unchanged"
    SUPPORT_CONTACT_INVALID = "support_contact_invalid"
    TOO_MANY_API_TOKENS = auto()
    USERNAME_TAKEN = "username_taken"
