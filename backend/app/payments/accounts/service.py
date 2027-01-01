"""Accounts, their passkeys and their sessions. An account exists only once its first passkey
verifies, and each challenge answers once. Changing where money goes or who can sign in needs a fresh passkey check, so
a stolen session cannot do either."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import hashlib
from http import HTTPStatus
import secrets
from urllib.parse import urlsplit

from eth_utils import is_address, to_checksum_address
from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticationCredential,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from webauthn.registration.verify_registration_response import VerifiedRegistration

from app.infrastructure.evm_rpc_api.endpoint import ZERO_ADDRESS
from app.payments.accounts.enums import AccountErrorCode, ChallengePurpose
from app.payments.accounts.models import AccountAccess, GatewayDepositAddressCheck
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.accounts.repository import AccountRepository
from app.payments.accounts.tables import Account, AccountPasskey, AccountSession, PasskeyChallenge
from app.payments.chains.service import ChainsService
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)

# Methods that change nothing; any other method on the cookie needs a matching Origin (CSRF, on top of SameSite).
# constant: the API document (openapi_contract.py) must name the same methods this check lets through
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class AccountService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        public_base_url: str,
        chains_service: ChainsService,
        session_lifetime: timedelta = timedelta(days=30),
        ceremony_timeout_milliseconds: int = 300_000,
    ) -> None:
        self.repository = AccountRepository(session=session)
        self.session_lifetime = session_lifetime
        self.ceremony_timeout_milliseconds = ceremony_timeout_milliseconds
        # A passkey belongs to the host of ``PAY_PUBLIC_BASE_URL``, checked at startup. The host
        # can't be an IP address, so it is ``localhost`` locally (https://www.w3.org/TR/webauthn-3/#rp-id).
        public_origin = urlsplit(public_base_url)
        if (hostname := public_origin.hostname) is None:
            raise ValueError("public_base_url must carry a host")
        self.relying_party_id = hostname
        # scheme://host[:port], exactly as a browser writes it in clientDataJSON and the Origin header.
        self.expected_origin = f"{public_origin.scheme}://{public_origin.netloc}".lower()
        self.account_preferences_service = AccountPreferencesService(session, chains_service=chains_service)

    def hash_secret_token(self, token: str) -> str:
        """The SHA-256 hex a session's, API token's or enrollment link's row stores; the token itself is never
        stored."""
        return hashlib.sha256(token.encode()).hexdigest()

    def hash_challenge(self, challenge: bytes) -> str:
        return hashlib.sha256(challenge).hexdigest()

    def read_signed_challenge(self, credential_json: dict[str, JsonValue]) -> bytes:
        """The challenge the authenticator signed. A passkey prompt inside another site's iframe (``crossOrigin``) is a
        400, since none of our pages is framed and py_webauthn does not check it
        (https://www.w3.org/TR/webauthn-3/#sctn-verifying-assertion)."""
        match credential_json:
            case {"response": {"clientDataJSON": str() as client_data_text}}:
                try:
                    client_data = parse_client_data_json(base64url_to_bytes(client_data_text))
                except (WebAuthnException, ValueError) as parse_error:
                    raise HTTPException(
                        status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID
                    ) from parse_error
            case _:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID
                )
        if client_data.cross_origin is True:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID)
        return client_data.challenge

    def describe_passkeys(self, account_passkeys: list[AccountPasskey]) -> list[PublicKeyCredentialDescriptor]:
        """The passkeys as WebAuthn options list them, each with the transports py_webauthn knows."""
        known_transports = {transport.value for transport in AuthenticatorTransport}
        return [
            PublicKeyCredentialDescriptor(
                id=account_passkey.credential_id,
                transports=[
                    AuthenticatorTransport(name) for name in account_passkey.transports if name in known_transports
                ],
            )
            for account_passkey in account_passkeys
        ]

    async def store_new_challenge(
        self,
        *,
        purpose: ChallengePurpose,
        account_id: int | None = None,
        sign_up_username: str | None = None,
        sign_up_payout_address: str | None = None,
        sign_up_user_handle: bytes | None = None,
        requested_payout_address: str | None = None,
        requested_change_digest: str | None = None,
    ) -> bytes:
        now = datetime.now(UTC)
        await self.repository.delete_expired_challenges(now=now)
        challenge = secrets.token_bytes(32)
        await self.repository.insert_challenge(
            PasskeyChallenge(
                challenge_hash=self.hash_challenge(challenge),
                purpose=purpose.value,
                # W3C WebAuthn Level 3: the ceremony timeout's recommended default is 300,000 ms of a 300,000 to 600,000
                # ms range (section 15.1, https://www.w3.org/TR/webauthn-3/#sctn-timeout-recommended-range), and
                # challenges "SHOULD be valid for a duration similar to the upper limit" of that range (section 13.4.3,
                # https://www.w3.org/TR/webauthn-3/#sctn-cryptographic-challenges). The challenge outlives the browser's
                # prompt (a hint), so a slow tap still verifies.
                expires_at=now + timedelta(minutes=10),
                account_id=account_id,
                sign_up_username=sign_up_username,
                sign_up_payout_address=sign_up_payout_address,
                sign_up_user_handle=sign_up_user_handle,
                requested_payout_address=requested_payout_address,
                requested_change_digest=requested_change_digest,
            )
        )
        return challenge

    async def consume_signed_challenge(
        self, credential_json: dict[str, JsonValue], *, purpose: ChallengePurpose
    ) -> tuple[bytes, PasskeyChallenge]:
        challenge = self.read_signed_challenge(credential_json)
        if (
            challenge_row := await self.repository.consume_unexpired_challenge(
                self.hash_challenge(challenge), purpose=purpose.value, now=datetime.now(UTC)
            )
        ) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        return challenge, challenge_row

    def verify_new_passkey(
        self, credential_json: dict[str, JsonValue], *, challenge: bytes
    ) -> tuple[VerifiedRegistration, list[str]]:
        try:
            credential = parse_registration_credential_json(credential_json)
            verified_registration = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.relying_party_id,
                expected_origin=self.expected_origin,
                require_user_verification=True,
            )
        except WebAuthnException as verification_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID
            ) from verification_error
        # "Verify that the credentialId is <= 1023 bytes" (W3C WebAuthn Level 3, section 7.1,
        # https://www.w3.org/TR/webauthn-3/#sctn-registering-a-new-credential).
        if len(verified_registration.credential_id) > 1023:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID)
        # A browser may leave them out.
        transports = (
            [transport.value for transport in credential.response.transports] if credential.response.transports else []
        )
        return verified_registration, transports

    async def insert_verified_passkey(
        self,
        verified_registration: VerifiedRegistration,
        *,
        transports: list[str],
        account_id: int,
        label: str,
    ) -> AccountPasskey:
        if await self.repository.find_passkey_by_credential_id(verified_registration.credential_id) is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_ALREADY_REGISTERED)
        passkey = AccountPasskey(
            account_id=account_id,
            credential_id=verified_registration.credential_id,
            public_key=verified_registration.credential_public_key,
            sign_count=verified_registration.sign_count,
            transports=transports,
            label=label,
        )
        try:
            return await self.repository.insert_passkey(passkey)
        except IntegrityError as duplicate_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_ALREADY_REGISTERED
            ) from duplicate_error

    def build_registration_options(
        self,
        *,
        challenge: bytes,
        user_handle: bytes,
        username: str,
        existing_passkeys: list[AccountPasskey],
    ) -> dict[str, JsonValue]:
        options = generate_registration_options(
            rp_id=self.relying_party_id,
            rp_name="Pay",
            user_id=user_handle,
            user_name=username,
            user_display_name=username,
            challenge=challenge,
            timeout=self.ceremony_timeout_milliseconds,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=self.describe_passkeys(existing_passkeys),
        )
        return options_to_json_dict(options)

    def build_authentication_options(
        self, *, challenge: bytes, allowed_passkeys: list[AccountPasskey]
    ) -> dict[str, JsonValue]:
        """With no passkeys named the browser offers every one it has for this site."""
        options = generate_authentication_options(
            rp_id=self.relying_party_id,
            challenge=challenge,
            timeout=self.ceremony_timeout_milliseconds,
            allow_credentials=self.describe_passkeys(allowed_passkeys),
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return options_to_json_dict(options)

    def normalize_payout_address(self, payout_address: str) -> str:
        if not is_address(payout_address) or (checksummed := to_checksum_address(payout_address)) == ZERO_ADDRESS:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PAYOUT_ADDRESS_INVALID)
        return checksummed

    async def raise_if_gateway_deposit_address(
        self, payout_address: str, *, gateway_deposit_address_check: GatewayDepositAddressCheck
    ) -> None:
        """A payout address is never one of this gateway's deposits (it would be swept back into itself)."""
        if await gateway_deposit_address_check(self.repository.session)(payout_address):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PAYOUT_ADDRESS_IS_DEPOSIT_ADDRESS
            )

    async def create_sign_up_options(
        self,
        *,
        username: str,
        payout_address: str,
        gateway_deposit_address_check: GatewayDepositAddressCheck,
    ) -> dict[str, JsonValue]:
        normalized_username = username.lower()
        checksummed_payout_address = self.normalize_payout_address(payout_address)
        await self.raise_if_gateway_deposit_address(
            checksummed_payout_address,
            gateway_deposit_address_check=gateway_deposit_address_check,
        )
        if await self.repository.username_exists(normalized_username):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.USERNAME_TAKEN)
        user_handle = secrets.token_bytes(32)
        challenge = await self.store_new_challenge(
            purpose=ChallengePurpose.SIGN_UP,
            sign_up_username=normalized_username,
            sign_up_payout_address=checksummed_payout_address,
            sign_up_user_handle=user_handle,
        )
        return self.build_registration_options(
            challenge=challenge, user_handle=user_handle, username=normalized_username, existing_passkeys=[]
        )

    async def sign_up(self, credential_json: dict[str, JsonValue], *, label: str) -> tuple[AccountAccess, SecretStr]:
        """Makes the account the sign-up challenge asked for, with this passkey, and signs it in: the account and the new
        session's token."""
        challenge, challenge_row = await self.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.SIGN_UP
        )
        if (
            challenge_row.sign_up_username is None
            or challenge_row.sign_up_payout_address is None
            or challenge_row.sign_up_user_handle is None
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        verified_registration, transports = self.verify_new_passkey(credential_json, challenge=challenge)
        if await self.repository.username_exists(challenge_row.sign_up_username):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.USERNAME_TAKEN)
        try:
            account = await self.repository.insert_account(
                Account(
                    username=challenge_row.sign_up_username,
                    payout_address=challenge_row.sign_up_payout_address,
                    passkey_user_handle=challenge_row.sign_up_user_handle,
                )
            )
        except IntegrityError as duplicate_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.USERNAME_TAKEN
            ) from duplicate_error
        account_passkey = await self.insert_verified_passkey(
            verified_registration, transports=transports, account_id=account.id, label=label
        )
        logger.info(
            "Account created with its first passkey", account_id=account.id, account_passkey_id=account_passkey.id
        )
        return await self.start_account_session(account, account_passkey=account_passkey)

    async def create_fresh_passkey_check_options(
        self,
        account_access: AccountAccess,
        *,
        purpose: ChallengePurpose,
        requested_payout_address: str | None = None,
        requested_change_digest: str | None = None,
    ) -> dict[str, JsonValue]:
        """WebAuthn request options for a fresh passkey check of the signed-in account: a new single-use challenge
        bound to this account and to ``purpose`` (and, for a payout change, the address; for a Monero wallet change
        or a passkey deletion, the digest of what it approves), only this account's passkeys allowed, user
        verification required."""
        account_passkeys = await self.repository.list_account_passkeys(account_access.account_id)
        challenge = await self.store_new_challenge(
            purpose=purpose,
            account_id=account_access.account_id,
            requested_payout_address=requested_payout_address,
            requested_change_digest=requested_change_digest,
        )
        return self.build_authentication_options(challenge=challenge, allowed_passkeys=account_passkeys)

    def parse_passkey_answer(self, credential_json: dict[str, JsonValue]) -> AuthenticationCredential:
        try:
            return parse_authentication_credential_json(credential_json)
        except WebAuthnException as parse_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID
            ) from parse_error

    def verify_passkey_answer(
        self, credential: AuthenticationCredential, *, account_passkey: AccountPasskey, challenge: bytes
    ) -> int:
        """Checks the answer's signature with the stored passkey and returns its new sign count."""
        try:
            return verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.relying_party_id,
                expected_origin=self.expected_origin,
                credential_public_key=account_passkey.public_key,
                credential_current_sign_count=account_passkey.sign_count,
                require_user_verification=True,
            ).new_sign_count
        except WebAuthnException as verification_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID
            ) from verification_error

    async def verify_fresh_passkey_check(
        self,
        account_access: AccountAccess,
        *,
        purpose: ChallengePurpose,
        credential_json: dict[str, JsonValue],
        requested_payout_address: str | None = None,
        requested_change_digest: str | None = None,
    ) -> tuple[Account, AccountPasskey]:
        """Checks a passkey answer made for this account, this ``purpose`` and exactly this change, and returns the
        account's row locked. Once it verifies the challenge is used up for good, even when the request fails later, so
        run every check that needs no lock before this one."""
        challenge = self.read_signed_challenge(credential_json)
        credential = self.parse_passkey_answer(credential_json)
        challenge_row = await self.repository.find_unexpired_challenge(
            self.hash_challenge(challenge), purpose=purpose.value, now=datetime.now(UTC)
        )
        if (
            challenge_row is None
            or challenge_row.account_id != account_access.account_id
            or challenge_row.requested_payout_address != requested_payout_address
            or challenge_row.requested_change_digest != requested_change_digest
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        if (account := await self.repository.find_account_for_update(account_access.account_id)) is None:
            raise HTTPException(status_code=HTTPStatus.UNAUTHORIZED, detail=RequestErrorCode.ACCOUNT_GONE)
        account_passkey = await self.repository.find_passkey_by_credential_id(credential.raw_id)
        # The account was identified before the ceremony (the session), so the credential must be one of its own,
        # and a userHandle, when sent, must be its handle (W3C WebAuthn Level 3, section 7.2, step 6).
        if (
            account_passkey is None
            or account_passkey.account_id != account.id
            or credential.response.user_handle not in {None, account.passkey_user_handle}
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_NOT_FOR_THIS_ACCOUNT
            )
        if not await self.repository.consume_challenge_and_record_passkey_use_committed(
            challenge_row.id,
            account_passkey_id=account_passkey.id,
            sign_count=self.verify_passkey_answer(credential, account_passkey=account_passkey, challenge=challenge),
            used_at=datetime.now(UTC),
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        return account, account_passkey

    async def create_payout_address_change_options(
        self,
        account_access: AccountAccess,
        *,
        payout_address: str,
        gateway_deposit_address_check: GatewayDepositAddressCheck,
    ) -> dict[str, JsonValue]:
        """Fresh passkey check options approving ``payout_address`` (checked as at sign-up, and it must be a new one)."""
        if (requested_payout_address := self.normalize_payout_address(payout_address)) == account_access.payout_address:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PAYOUT_ADDRESS_UNCHANGED)
        await self.raise_if_gateway_deposit_address(
            requested_payout_address,
            gateway_deposit_address_check=gateway_deposit_address_check,
        )
        return await self.create_fresh_passkey_check_options(
            account_access,
            purpose=ChallengePurpose.CHANGE_PAYOUT_ADDRESS,
            requested_payout_address=requested_payout_address,
        )

    async def change_payout_address(
        self,
        account_access: AccountAccess,
        *,
        payout_address: str,
        credential_json: dict[str, JsonValue],
        gateway_deposit_address_check: GatewayDepositAddressCheck,
    ) -> str:
        """Changes the payout address, in ``account_access`` too, and returns the one it replaced, once a ``change_payout`` passkey check made for this
        account and this address verifies (``verify_fresh_passkey_check``)."""
        requested_payout_address = self.normalize_payout_address(payout_address)
        # Before the passkey check, so the only thing left to fail after it is a change that landed meanwhile.
        if account_access.payout_address == requested_payout_address:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PAYOUT_ADDRESS_UNCHANGED)
        await self.raise_if_gateway_deposit_address(
            requested_payout_address,
            gateway_deposit_address_check=gateway_deposit_address_check,
        )
        account, account_passkey = await self.verify_fresh_passkey_check(
            account_access,
            purpose=ChallengePurpose.CHANGE_PAYOUT_ADDRESS,
            credential_json=credential_json,
            requested_payout_address=requested_payout_address,
        )
        if account.payout_address == requested_payout_address:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PAYOUT_ADDRESS_UNCHANGED)
        previous_payout_address = account.payout_address
        await self.repository.update_payout_address(account.id, payout_address=requested_payout_address)
        account_access.payout_address = requested_payout_address
        logger.info(
            "Account's payout address changed after a fresh passkey check",
            account_id=account.id,
            account_passkey_id=account_passkey.id,
        )
        return previous_payout_address

    async def find_operator_account_id(self, operator_alert_account_id: int | None) -> int | None:
        """The account operator alerts go to (2026-10-12): the first ``PAY_OPERATOR_ACCOUNT_IDS`` names, pinned by id
        because payout addresses are not verified and anyone can sign up with the operator's. None when the list is
        empty or its first id names no account."""
        if operator_alert_account_id is None:
            return None
        if await self.repository.find_account(operator_alert_account_id) is None:
            return None
        return operator_alert_account_id

    async def list_missing_account_ids(self, account_ids: Sequence[int]) -> list[int]:
        """The given ids no account has, in the given order."""
        existing_account_ids = await self.repository.list_existing_account_ids(account_ids)
        return [account_id for account_id in account_ids if account_id not in existing_account_ids]

    async def create_sign_in_options(self) -> dict[str, JsonValue]:
        challenge = await self.store_new_challenge(purpose=ChallengePurpose.SIGN_IN)
        return self.build_authentication_options(challenge=challenge, allowed_passkeys=[])

    async def sign_in_with_passkey(self, credential_json: dict[str, JsonValue]) -> tuple[AccountAccess, SecretStr]:
        """The account and the new session's token."""
        credential = self.parse_passkey_answer(credential_json)
        challenge, _challenge_row = await self.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.SIGN_IN
        )
        if (account_passkey := await self.repository.find_passkey_by_credential_id(credential.raw_id)) is None:
            raise HTTPException(status_code=HTTPStatus.UNAUTHORIZED, detail=RequestErrorCode.PASSKEY_UNKNOWN)
        new_sign_count = self.verify_passkey_answer(credential, account_passkey=account_passkey, challenge=challenge)
        if (account := await self.repository.find_account(account_passkey.account_id)) is None:
            raise HTTPException(status_code=HTTPStatus.UNAUTHORIZED, detail=RequestErrorCode.PASSKEY_ACCOUNT_GONE)
        # Nobody was named before a discoverable sign-in, so the userHandle must be present and be the account's
        # handle (W3C WebAuthn Level 3, section 7.2, https://www.w3.org/TR/webauthn-3/#sctn-verifying-assertion).
        if credential.response.user_handle != account.passkey_user_handle:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_RESPONSE_INVALID)
        await self.repository.record_passkey_use(
            account_passkey.id, sign_count=new_sign_count, used_at=datetime.now(UTC)
        )
        return await self.start_account_session(account, account_passkey=account_passkey)

    async def start_account_session(
        self, account: Account, *, account_passkey: AccountPasskey
    ) -> tuple[AccountAccess, SecretStr]:
        """The account and the new session's token, which the cookie carries; only its SHA-256 is stored."""
        now = datetime.now(UTC)
        await self.repository.delete_expired_sessions(now=now)
        session_token = secrets.token_urlsafe(32)
        account_session = await self.repository.insert_session(
            self.hash_secret_token(session_token),
            account_passkey_id=account_passkey.id,
            expires_at=now + self.session_lifetime,
        )
        logger.info(
            "Account signed in with a passkey",
            account_id=account.id,
            account_passkey_id=account_passkey.id,
            account_session_id=account_session.id,
        )
        account_access = await self.build_account_access(account, account_session=account_session)
        return account_access, SecretStr(session_token)

    async def build_account_access(self, account: Account, *, account_session: AccountSession) -> AccountAccess:
        account_preferences_service = self.account_preferences_service
        return AccountAccess(
            account_id=account.id,
            username=account.username,
            payout_address=account.payout_address,
            account_session_id=account_session.id,
            account_passkey_id=account_session.account_passkey_id,
            accepted_asset_symbols_by_chain=await account_preferences_service.resolve_accepted_asset_symbols_by_chain(
                account.id, saved_by_chain=account.accepted_asset_symbols_by_chain
            ),
            confirmations_final_by_chain=account_preferences_service.resolve_saved_values_of_enabled_chains(
                account.confirmations_final_by_chain
            ),
            invoice_lifetime_seconds_by_chain=account_preferences_service.resolve_saved_values_of_enabled_chains(
                account.invoice_lifetime_seconds_by_chain
            ),
            accuracy_percent_by_chain=account_preferences_service.resolve_saved_values_of_enabled_chains(
                account.accuracy_percent_by_chain
            ),
            support_contact=account.support_contact,
        )

    async def sign_out(self, account_access: AccountAccess) -> None:
        if await self.repository.delete_session(account_access.account_session_id):
            logger.info("Account signed out", account_session_id=account_access.account_session_id)

    async def authenticate_account(
        self, session_token: SecretStr | None, *, request_method: str, origin_header: str | None, challenge: str
    ) -> AccountAccess:
        """``find_account_access`` for a route that needs an account: no cookie or a dead session is a 401 that names
        ``challenge`` in ``WWW-Authenticate``."""
        if session_token is None:
            raise HTTPException(
                status_code=HTTPStatus.UNAUTHORIZED,
                detail=RequestErrorCode.UNAUTHORIZED,
                headers={"WWW-Authenticate": challenge},
            )
        if (
            account_access := await self.find_account_access(
                session_token, request_method=request_method, origin_header=origin_header
            )
        ) is None:
            raise HTTPException(
                status_code=HTTPStatus.UNAUTHORIZED,
                detail=RequestErrorCode.ACCOUNT_SESSION_EXPIRED,
                headers={"WWW-Authenticate": challenge},
            )
        return account_access

    async def find_account_access(
        self, session_token: SecretStr | None, *, request_method: str, origin_header: str | None
    ) -> AccountAccess | None:
        """The session cookie's unexpired session (an Authorization header counts for nothing), or None when signed out:
        no cookie or a dead session. With a live session, a request that changes something needs ``Origin`` equal to the
        public origin."""
        if session_token is None:
            return None
        session_token_hash = self.hash_secret_token(session_token.get_secret_value())
        if (found := await self.repository.find_unexpired_session(session_token_hash, now=datetime.now(UTC))) is None:
            return None
        if request_method.upper() not in SAFE_HTTP_METHODS and (
            origin_header is None or origin_header.lower() != self.expected_origin
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.ORIGIN_MISMATCH)
        account_session, account = found
        return await self.build_account_access(account, account_session=account_session)

    async def find_live_session_account_ids(self, account_session_ids: list[int]) -> dict[int, int]:
        """``find_account_access``'s session check for many sessions at once, by session id (the account event
        stream's shared poller): account id by session id, for those still unexpired. A sign-out or a deleted passkey
        deletes the session, so it is missing here."""
        if not account_session_ids:
            return {}
        return await self.repository.list_unexpired_session_account_ids(account_session_ids, now=datetime.now(UTC))
