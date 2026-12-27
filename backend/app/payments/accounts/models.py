"""What the account service takes and returns.

Wire bodies of the account, passkey and session routes (PLAN.md section 7.1).

Typed log records of accounts, passkeys and sessions. Ids only: never a username, an address, a token, a
credential or a client IP.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
import logging
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.chains.invoice_payment_terms import AccuracyPercent, InvoiceLifetimeSeconds
from app.shared.logging import LogEvent
from app.shared.models import ApiRequest, ApiResponse, SingleLineText

# `__Host-`: the browser takes it only with Secure, Path=/ and no Domain, so no subdomain can set or shadow it
# (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#cookie_prefixes).
ACCOUNT_SESSION_COOKIE_NAME = "__Host-pay_account_session"


# (session, checksummed address): True when it is one of this gateway's deposit addresses, an invoice's or a static
# one; never a payout address or an invoice destination, since money sent there would only be swept back to it
# (2026-10-21). Built in the static deposit addresses domain and handed down by app/lifespan, as the domains below it
# cannot import it. A plain Callable, as ``InvoiceCallbackUrlCheck``: InvoiceWiring (a pydantic model) holds it.
GatewayDepositAddressCheck = Callable[[AsyncSession, str], Awaitable[bool]]


class AccountAccess(BaseModel):
    """The signed-in account a request came with."""

    model_config = ConfigDict(frozen=True)

    account_id: int
    username: str
    payout_address: str
    account_session_id: int
    account_passkey_id: int
    # Every enabled chain's starting coins: the account's saved ones, else the chain's defaults.
    accepted_asset_symbols_by_chain: dict[str, list[str]]
    # The confirmations an XMR invoice counts final at, per enabled Monero chain key; a chain left out stands at the
    # chain's default.
    confirmations_final_by_chain: dict[str, int]
    # The payment window (seconds) and accepted shortfall (percent, a decimal string) the account's invoices take per
    # enabled chain key when their maker sets none; a chain left out stands at the server's default.
    invoice_lifetime_seconds_by_chain: dict[str, int]
    accuracy_percent_by_chain: dict[str, str]
    # As saved: an email address, a Telegram handle or an https link; None when unset.
    support_contact: str | None

    # Keyword constructors, not model_copy(update=...), which neither ty nor Pydantic checks (semgrep
    # no-model-copy-update).
    def with_payout_address(self, payout_address: str) -> "AccountAccess":
        """The same access after a payout address change."""
        return AccountAccess(
            account_id=self.account_id,
            username=self.username,
            payout_address=payout_address,
            account_session_id=self.account_session_id,
            account_passkey_id=self.account_passkey_id,
            accepted_asset_symbols_by_chain=self.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=self.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=self.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=self.accuracy_percent_by_chain,
            support_contact=self.support_contact,
        )

    def with_accepted_asset_symbols_by_chain(
        self, accepted_asset_symbols_by_chain: dict[str, list[str]]
    ) -> "AccountAccess":
        """The same access after the accepted coins were saved."""
        return AccountAccess(
            account_id=self.account_id,
            username=self.username,
            payout_address=self.payout_address,
            account_session_id=self.account_session_id,
            account_passkey_id=self.account_passkey_id,
            accepted_asset_symbols_by_chain=accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=self.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=self.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=self.accuracy_percent_by_chain,
            support_contact=self.support_contact,
        )

    def with_confirmations_final_by_chain(self, confirmations_final_by_chain: dict[str, int]) -> "AccountAccess":
        """The same access after the XMR confirmations were saved."""
        return AccountAccess(
            account_id=self.account_id,
            username=self.username,
            payout_address=self.payout_address,
            account_session_id=self.account_session_id,
            account_passkey_id=self.account_passkey_id,
            accepted_asset_symbols_by_chain=self.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=self.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=self.accuracy_percent_by_chain,
            support_contact=self.support_contact,
        )

    def with_invoice_payment_terms_by_chain(
        self, *, invoice_lifetime_seconds_by_chain: dict[str, int], accuracy_percent_by_chain: dict[str, str]
    ) -> "AccountAccess":
        """The same access after the per-chain payment windows and shortfalls were saved."""
        return AccountAccess(
            account_id=self.account_id,
            username=self.username,
            payout_address=self.payout_address,
            account_session_id=self.account_session_id,
            account_passkey_id=self.account_passkey_id,
            accepted_asset_symbols_by_chain=self.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=self.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=accuracy_percent_by_chain,
            support_contact=self.support_contact,
        )

    def with_support_contact(self, support_contact: str | None) -> "AccountAccess":
        """The same access after the support contact was saved."""
        return AccountAccess(
            account_id=self.account_id,
            username=self.username,
            payout_address=self.payout_address,
            account_session_id=self.account_session_id,
            account_passkey_id=self.account_passkey_id,
            accepted_asset_symbols_by_chain=self.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=self.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=self.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=self.accuracy_percent_by_chain,
            support_contact=support_contact,
        )


class AccountApiTokenAccess(BaseModel):
    """The account a bearer API token stands for. Only the routes an account's server calls take
    it: its invoices, its quantity links, its invoice and static deposit address events (2026-10-21) and its static
    deposit addresses (PLAN.md section 17); never a route that changes where money
    or notifications go."""

    model_config = ConfigDict(frozen=True)

    account_id: int
    payout_address: str
    account_api_token_id: int
    # As on ``AccountAccess``: what an invoice made with no network or coin field offers.
    accepted_asset_symbols_by_chain: dict[str, list[str]]


class AccountApiTokenSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    # `tok_...`: the id the API sends; the integer one stays internal.
    account_api_token_public_id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None


class CreatedAccountApiToken(BaseModel):
    """A token just made: the plaintext goes out once in this answer and is never stored."""

    model_config = ConfigDict(frozen=True)

    summary: AccountApiTokenSummary
    token: SecretStr


class AccountPasskeySummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    # `pk_...`: the id the API sends; the integer one stays internal.
    account_passkey_public_id: str
    label: str
    created_at: datetime
    last_used_at: datetime | None
    # The passkey the asking session signed in with (`account_sessions.account_passkey_id`): the one in hand.
    used_by_current_session: bool


class StartedAccountSession(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_session_id: int
    # Set as the cookie once; only its SHA-256 is stored.
    session_token: SecretStr
    username: str
    payout_address: str
    accepted_asset_symbols_by_chain: dict[str, list[str]]
    confirmations_final_by_chain: dict[str, int]
    invoice_lifetime_seconds_by_chain: dict[str, int]
    accuracy_percent_by_chain: dict[str, str]
    support_contact: str | None


class SavedInvoicePaymentTerms(BaseModel):
    """An account's saved payment window and shortfall per chain key, as a new invoice of its reads them; a chain left
    out takes the server's default."""

    model_config = ConfigDict(frozen=True)

    lifetime_seconds_by_chain: dict[str, int]
    accuracy_percent_by_chain: dict[str, Decimal]


class PayoutAddressChange(BaseModel):
    """A payout address change a fresh passkey check approved: both addresses checksummed."""

    model_config = ConfigDict(frozen=True)

    previous_payout_address: str
    payout_address: str


class SellerSupportContact(BaseModel):
    """An account's support contact as the payer page links it."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["email", "telegram", "url"]
    # What the contact reads as: the email address, `@name`, or the link.
    display_text: str
    # `mailto:...`, `https://t.me/name` or the https link itself; never another scheme.
    href: str


class MintedPasskeyEnrollmentLink(BaseModel):
    """A new enrollment link: the whole link carries its token, so it is shown once and never logged."""

    model_config = ConfigDict(frozen=True)

    passkey_enrollment_link_id: int
    link: SecretStr
    expires_at: datetime


class PasskeyEnrollment(BaseModel):
    """What an enrollment through a link made: the passkey and the signed-in session it opened."""

    model_config = ConfigDict(frozen=True)

    account_id: int
    started_session: StartedAccountSession


ADDRESS_PATTERN = r"^0x[0-9a-fA-F]{40}$"


class SignUpOptionsRequest(ApiRequest):
    # 3 to 20 of a-z, 0-9 and _, any case (stored lowercased).
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    payout_address: str = Field(pattern=ADDRESS_PATTERN)


class PasskeyCredentialRequest(ApiRequest):
    """Sign-up and adding a passkey: the new passkey's name and `credential.toJSON()` of what
    navigator.credentials.create() returned."""

    label: SingleLineText = Field(min_length=1, max_length=100)
    credential: dict[str, JsonValue]


class PasskeyEnrollmentOptionsRequest(ApiRequest):
    """The token from an enrollment link's fragment (`/enroll-passkey#<token>`)."""

    token: str = Field(min_length=1, max_length=128)


class EnrollPasskeyRequest(PasskeyCredentialRequest):
    """The enrollment link's token with the new passkey's name and credential, as when adding a passkey."""

    token: str = Field(min_length=1, max_length=128)


class SignInWithPasskeyRequest(ApiRequest):
    # `credential.toJSON()` of the PublicKeyCredential that navigator.credentials.get() returned.
    credential: dict[str, JsonValue]


class AccountPasskeyResponse(ApiResponse):
    # `pk_...`
    id: str
    label: str
    created_at: datetime
    last_used_at: datetime | None
    # True for the passkey this session signed in with (`/settings` marks it "Signed in with this").
    used_by_current_session: bool


class FreshPasskeyCheckRequest(ApiRequest):
    """`credential.toJSON()` of what navigator.credentials.get() returned for a fresh passkey check's options:
    `POST /account-passkeys/registration-options` (from `POST /account-passkeys/addition-options`) and
    `POST /account-passkeys/{id}/deletion` (from `POST /account-passkeys/{id}/deletion-options`)."""

    credential: dict[str, JsonValue]


class RenameAccountPasskeyRequest(ApiRequest):
    """PATCH /account-passkeys/{id}: the passkey's new name."""

    label: SingleLineText = Field(min_length=1, max_length=100)


class AccountPasskeyListResponse(ApiResponse):
    passkeys: list[AccountPasskeyResponse]


class AccountSessionResponse(ApiResponse):
    username: str
    payout_address: str
    # Every enabled chain's key and the coins its invoices start with ticked: saved, else the chain's defaults.
    accepted_assets_by_chain: dict[str, list[str]]
    # Every enabled Monero chain's key and the confirmations its XMR invoices count final at: the account's saved
    # number where it set one; a chain left out stands at the chain's default.
    confirmations_final_by_chain: dict[str, int]
    # Every enabled chain's key and the payment window (seconds) and accepted shortfall (percent, a decimal string) its
    # invoices take when their maker sets none: the account's saved one where it set one; a chain left out stands at
    # the server's default (`GET /chains` lists it per chain).
    invoice_lifetime_seconds_by_chain: dict[str, int]
    accuracy_percent_by_chain: dict[str, str]
    # As saved (an email address, `@telegram_name` or an https link); null when unset.
    support_contact: str | None


# One chain's coins, as `assets` in POST /invoices: 1 to 16 symbols, matched case-insensitively.
AcceptedAssetSymbols = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=20)]], Field(min_length=1, max_length=16)
]

# One Monero chain's confirmations before an output counts final: 1 is trusting, the chain default is chains.toml's.
ConfirmationsFinal = Annotated[int, Field(ge=1, le=100)]


class UpdateCurrentAccountRequest(ApiRequest):
    """PATCH /accounts/current: only the fields sent change. A chain left out of `accepted_assets_by_chain` keeps its
    saved coins."""

    accepted_assets_by_chain: dict[str, AcceptedAssetSymbols] | None = Field(default=None, max_length=8)
    # The confirmations an XMR invoice counts final at, per enabled Monero chain key. A chain left
    # out keeps its saved number; a number below the chain default is the receiver accepting the reorg risk; `null`
    # clears the chain's saved number back to the default.
    confirmations_final_by_chain: dict[str, ConfirmationsFinal | None] | None = Field(default=None, max_length=8)
    # The payment window and the accepted shortfall per enabled chain key, for the account's invoices, quantity links
    # and schedules made without one (300 to 43200 seconds; 0 to 5 percent, a number or a decimal string). A chain
    # left out keeps its saved value; `null` clears it back to the server's default. Invoices already made keep theirs.
    invoice_lifetime_seconds_by_chain: dict[str, InvoiceLifetimeSeconds | None] | None = Field(
        default=None, max_length=8
    )
    accuracy_percent_by_chain: dict[str, AccuracyPercent | None] | None = Field(default=None, max_length=8)
    # An email address, a Telegram handle (`@name`, 5 to 32 of A-Z, a-z, 0-9, _) or an https link; "" or null clears
    # it. Left out, it stays.
    support_contact: SingleLineText | None = Field(default=None, max_length=200)


class PayoutAddressChangeOptionsRequest(ApiRequest):
    """POST /accounts/current/payout-address-change-options: the address the passkey check will approve."""

    payout_address: str = Field(pattern=ADDRESS_PATTERN)


class CreateApiTokenRequest(ApiRequest):
    """POST /account-api-tokens: the token's name and `credential.toJSON()` of the PublicKeyCredential that
    navigator.credentials.get() returned for `POST /account-api-tokens/creation-options`."""

    name: SingleLineText = Field(min_length=1, max_length=100)
    credential: dict[str, JsonValue]


class AccountApiTokenResponse(ApiResponse):
    # `tok_...`
    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None


class CreatedAccountApiTokenResponse(AccountApiTokenResponse):
    # `pay_tok_...`: in this answer only; it is never shown again.
    token: str


class AccountApiTokenListResponse(ApiResponse):
    api_tokens: list[AccountApiTokenResponse]


class ChangePayoutAddressRequest(ApiRequest):
    """PUT /accounts/current/payout-address: the same address and `credential.toJSON()` of the PublicKeyCredential
    that navigator.credentials.get() returned for those options."""

    payout_address: str = Field(pattern=ADDRESS_PATTERN)
    credential: dict[str, JsonValue]


class AccountCreated(LogEvent):
    message = "Account created with its first passkey"
    operation = "account_sign_up"
    account_id: int
    account_passkey_id: int


class AccountPasskeyAdded(LogEvent):
    message = "Passkey added to an account"
    operation = "account_passkey_registration"
    account_id: int
    account_passkey_id: int


class AccountPasskeyDeleted(LogEvent):
    message = "Account passkey deleted; its sessions ended"
    operation = "account_passkey_deletion"
    account_id: int
    account_passkey_id: int


class AccountAcceptedAssetsSaved(LogEvent):
    message = "Account's starting coins saved"
    operation = "account_settings"
    account_id: int
    chain_keys: list[str]


class AccountConfirmationsFinalSaved(LogEvent):
    message = "Account's confirmations before an XMR payment counts final saved"
    operation = "account_settings"
    account_id: int
    chain_keys: list[str]


class AccountInvoicePaymentTermsSaved(LogEvent):
    message = "Account's per-chain payment window and accepted shortfall saved"
    operation = "account_settings"
    account_id: int
    chain_keys: list[str]


class AccountPayoutAddressChanged(LogEvent):
    message = "Account's payout address changed after a fresh passkey check"
    operation = "account_payout_address_change"
    account_id: int
    account_passkey_id: int


class AccountSupportContactSaved(LogEvent):
    message = "Account's support contact saved"
    operation = "account_settings"
    account_id: int
    # Whether one is set now (False: cleared); never the contact itself.
    support_contact_set: bool


class AccountSignedInWithPasskey(LogEvent):
    message = "Account signed in with a passkey"
    operation = "account_sign_in"
    account_id: int
    account_passkey_id: int
    account_session_id: int


class PasskeyCeremonyRefused(LogEvent):
    level = logging.WARNING
    message = "A sign-up, passkey registration, sign-in or fresh passkey check was refused"
    operation = "account_sign_in"
    ceremony: str
    # The refusal's error code (`passkey_response_invalid`, `passkey_challenge_expired`, `username_taken`, ...).
    reason: str


class AccountApiTokenCreated(LogEvent):
    message = "API token created after a fresh passkey check"
    operation = "account_api_token"
    account_id: int
    account_api_token_id: int
    account_passkey_id: int


class AccountApiTokenRevoked(LogEvent):
    message = "API token revoked"
    operation = "account_api_token"
    account_id: int
    account_api_token_id: int


class AccountApiTokenRefused(LogEvent):
    level = logging.WARNING
    message = "A bearer request carried an API token that is malformed, unknown or revoked"
    operation = "account_api_token"
    # `malformed` or `unknown` (a revoked token is unknown); never the token or its hash.
    reason: str


class AccountSignedOut(LogEvent):
    message = "Account signed out"
    operation = "account_sign_out"
    account_session_id: int


class PasskeyEnrollmentLinkMinted(LogEvent):
    message = "Operator minted a one-time passkey enrollment link"
    operation = "account_passkey_enrollment"
    account_id: int
    passkey_enrollment_link_id: int


class AccountPasskeyEnrolledByLink(LogEvent):
    message = "Passkey added to an account through a one-time enrollment link"
    operation = "account_passkey_enrollment"
    account_id: int
    account_passkey_id: int
    passkey_enrollment_link_id: int
