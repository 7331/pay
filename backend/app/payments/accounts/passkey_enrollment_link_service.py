"""One-time links that add a passkey without signing in, the only way back for an account whose passkeys are gone
(PLAN.md section 7). Only the operator can mint one, from the shell, and a new link replaces the account's unused ones.
The token is in the URL's fragment, which browsers never send, so no access log has it."""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import re
import secrets

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.accounts.enums import AccountErrorCode, ChallengePurpose
from app.payments.accounts.models import MintedPasskeyEnrollmentLink, PasskeyEnrollment
from app.payments.accounts.repository import AccountRepository
from app.payments.accounts.secret_token_hasher import SecretTokenHasher
from app.payments.accounts.service import AccountService
from app.payments.accounts.tables import AccountPasskeyEnrollmentLink
from app.payments.chains.service import ChainsService

logger = structlog.get_logger(__name__)

PASSKEY_ENROLLMENT_LINK_PATH = "/enroll-passkey"
PASSKEY_ENROLLMENT_TOKEN_RANDOM_BYTES = 32
PASSKEY_ENROLLMENT_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


class PasskeyEnrollmentLinkService:
    def __init__(self, session: AsyncSession, *, public_base_url: str, chains_service: ChainsService) -> None:
        self.repository = AccountRepository(session=session)
        self.account_service = AccountService(session, public_base_url=public_base_url, chains_service=chains_service)
        self.secret_token_hasher = SecretTokenHasher()

    async def mint_passkey_enrollment_link(self, username: str, *, lifetime: timedelta) -> MintedPasskeyEnrollmentLink:
        account = await self.repository.find_account_by_username(username.lower())
        if account is None:
            raise ValueError(f"no account is called {username.lower()}")
        token = secrets.token_urlsafe(PASSKEY_ENROLLMENT_TOKEN_RANDOM_BYTES)
        enrollment_link = await self.repository.replace_unused_passkey_enrollment_links(
            AccountPasskeyEnrollmentLink(
                account_id=account.id,
                token_hash=self.secret_token_hasher.hash_secret_token(token),
                expires_at=datetime.now(UTC) + lifetime,
            )
        )
        logger.info(
            "Operator minted a one-time passkey enrollment link",
            account_id=account.id,
            passkey_enrollment_link_id=enrollment_link.id,
        )
        public_origin = self.account_service.relying_party.expected_origin
        return MintedPasskeyEnrollmentLink(
            passkey_enrollment_link_id=enrollment_link.id,
            link=SecretStr(f"{public_origin}{PASSKEY_ENROLLMENT_LINK_PATH}#{token}"),
            expires_at=enrollment_link.expires_at,
        )

    async def find_usable_link(self, token: SecretStr, *, lock: bool) -> AccountPasskeyEnrollmentLink:
        token_text = token.get_secret_value()
        enrollment_link = (
            await self.repository.find_passkey_enrollment_link(
                self.secret_token_hasher.hash_secret_token(token_text), lock=lock
            )
            if PASSKEY_ENROLLMENT_TOKEN_PATTERN.fullmatch(token_text)
            else None
        )
        if enrollment_link is None:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_NOT_FOUND
            )
        if enrollment_link.used_at is not None:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_USED
            )
        if enrollment_link.expires_at <= datetime.now(UTC):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_EXPIRED
            )
        return enrollment_link

    async def create_enrollment_options(self, token: SecretStr) -> dict[str, JsonValue]:
        """The "add a passkey" registration options for the link's account, with a challenge only this link answers."""
        enrollment_link = await self.find_usable_link(token, lock=False)
        account = await self.repository.find_account(enrollment_link.account_id)
        if account is None:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_NOT_FOUND
            )
        challenge = await self.account_service.store_new_challenge(
            purpose=ChallengePurpose.ENROLL_PASSKEY,
            account_id=account.id,
            requested_change_digest=enrollment_link.token_hash,
        )
        return self.account_service.build_registration_options(
            challenge=challenge,
            user_handle=account.passkey_user_handle,
            username=account.username,
            existing_passkeys=await self.repository.list_account_passkeys(account.id),
        )

    async def enroll_passkey(
        self, token: SecretStr, *, credential_json: dict[str, JsonValue], label: str
    ) -> PasskeyEnrollment:
        """Adds the passkey once its ``enroll_passkey`` challenge for this link verifies, marks the link used and
        signs the browser in. The caller records the account event in the same transaction."""
        enrollment_link = await self.find_usable_link(token, lock=True)
        challenge, challenge_row = await self.account_service.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.ENROLL_PASSKEY
        )
        if (
            challenge_row.account_id != enrollment_link.account_id
            or challenge_row.requested_change_digest != enrollment_link.token_hash
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        account = await self.repository.find_account(enrollment_link.account_id)
        if account is None:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_NOT_FOUND
            )
        verified_registration = self.account_service.verify_new_passkey(credential_json, challenge=challenge)
        account_passkey = await self.account_service.insert_verified_passkey(
            verified_registration, credential_json=credential_json, account_id=account.id, label=label
        )
        await self.repository.mark_passkey_enrollment_link_used(enrollment_link.id, used_at=datetime.now(UTC))
        logger.info(
            "Passkey added to an account through a one-time enrollment link",
            account_id=account.id,
            account_passkey_id=account_passkey.id,
            passkey_enrollment_link_id=enrollment_link.id,
        )
        return PasskeyEnrollment(
            account_id=account.id,
            started_session=await self.account_service.start_account_session(account, account_passkey=account_passkey),
        )
