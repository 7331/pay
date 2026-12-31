"""The passkeys you see in ``/settings``. Adding and deleting one need a fresh passkey check, because a thief who adds a
passkey keeps the account after the stolen session ends
(https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html). An account whose passkeys are gone gets
back in with a one-time enrollment link, which only the operator can mint, from the shell."""

from datetime import UTC, datetime, timedelta
import hashlib
from http import HTTPStatus
import re
import secrets

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
import structlog

from app.payments.accounts.enums import AccountErrorCode, ChallengePurpose
from app.payments.accounts.models import AccountAccess, AccountPasskeyResponse
from app.payments.accounts.service import AccountService
from app.payments.accounts.tables import AccountPasskey, AccountPasskeyEnrollmentLink

logger = structlog.get_logger(__name__)

# The token follows it in the URL's fragment, which browsers never send, so no access log has it.
PASSKEY_ENROLLMENT_LINK_PATH = "/enroll-passkey"
PASSKEY_ENROLLMENT_TOKEN_RANDOM_BYTES = 32
PASSKEY_ENROLLMENT_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


class AccountPasskeyService:
    def __init__(self, account_service: AccountService) -> None:
        self.account_service = account_service
        self.repository = account_service.repository

    def hash_passkey_deletion(self, account_passkey_id: int) -> str:
        """What a ``delete_passkey`` challenge approves: SHA-256 hex of ``account_passkey|<id>``."""
        return hashlib.sha256(f"account_passkey|{account_passkey_id}".encode()).hexdigest()

    def present_account_passkey(
        self, account_passkey: AccountPasskey, *, account_access: AccountAccess
    ) -> AccountPasskeyResponse:
        return AccountPasskeyResponse(
            id=account_passkey.public_id,
            label=account_passkey.label,
            created_at=account_passkey.created_at,
            last_used_at=account_passkey.last_used_at,
            is_current_session=account_passkey.id == account_access.account_passkey_id,
        )

    async def list_passkeys(self, account_access: AccountAccess) -> list[AccountPasskeyResponse]:
        return [
            self.present_account_passkey(account_passkey, account_access=account_access)
            for account_passkey in await self.repository.list_account_passkeys(account_access.account_id)
        ]

    async def rename_passkey(
        self, account_access: AccountAccess, *, account_passkey_public_id: str, label: str
    ) -> AccountPasskeyResponse:
        if (
            account_passkey := await self.repository.update_account_passkey_label(
                account_passkey_public_id, account_id=account_access.account_id, label=label
            )
        ) is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.ACCOUNT_PASSKEY_NOT_FOUND)
        return self.present_account_passkey(account_passkey, account_access=account_access)

    async def create_add_passkey_approval_options(self, account_access: AccountAccess) -> dict[str, JsonValue]:
        """Fresh passkey check options approving a new passkey for this account."""
        return await self.account_service.create_fresh_passkey_check_options(
            account_access, purpose=ChallengePurpose.APPROVE_ADD_PASSKEY
        )

    async def create_add_passkey_options(
        self, account_access: AccountAccess, *, approval_credential_json: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        """Registration options for one more passkey, once the ``approve_passkey`` check verifies; their ``add_passkey``
        challenge is the only way to ``add_passkey``."""
        account, _approving_account_passkey = await self.account_service.verify_fresh_passkey_check(
            account_access,
            purpose=ChallengePurpose.APPROVE_ADD_PASSKEY,
            credential_json=approval_credential_json,
        )
        challenge = await self.account_service.store_new_challenge(
            purpose=ChallengePurpose.ADD_PASSKEY, account_id=account.id
        )
        return self.account_service.build_registration_options(
            challenge=challenge,
            user_handle=account.passkey_user_handle,
            username=account.username,
            existing_passkeys=await self.repository.list_account_passkeys(account.id),
        )

    async def add_passkey(
        self, account_access: AccountAccess, *, credential_json: dict[str, JsonValue], label: str
    ) -> AccountPasskeyResponse:
        """Adds the passkey made for an ``add_passkey`` challenge of this account. The caller records the account
        event in the same transaction."""
        challenge, challenge_row = await self.account_service.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.ADD_PASSKEY
        )
        if challenge_row.account_id != account_access.account_id:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        verified_registration, transports = self.account_service.verify_new_passkey(
            credential_json, challenge=challenge
        )
        account_passkey = await self.account_service.insert_verified_passkey(
            verified_registration,
            transports=transports,
            account_id=account_access.account_id,
            label=label,
        )
        logger.info(
            "Passkey added to an account", account_id=account_access.account_id, account_passkey_id=account_passkey.id
        )
        return self.present_account_passkey(account_passkey, account_access=account_access)

    async def find_deletable_passkey_id(self, account_access: AccountAccess, *, account_passkey_public_id: str) -> int:
        """The internal id of a passkey this account may delete. Its last one can't be, or nobody could sign in."""
        account_passkeys = await self.repository.list_account_passkeys(account_access.account_id)
        account_passkey_ids = {account_passkey.public_id: account_passkey.id for account_passkey in account_passkeys}
        if (account_passkey_id := account_passkey_ids.get(account_passkey_public_id)) is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.ACCOUNT_PASSKEY_NOT_FOUND)
        if len(account_passkeys) <= 1:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.LAST_PASSKEY)
        return account_passkey_id

    async def create_delete_passkey_options(
        self, account_access: AccountAccess, *, account_passkey_public_id: str
    ) -> dict[str, JsonValue]:
        """Fresh passkey check options approving the deletion of this one passkey; an error up front for one
        the account does not hold and for its last."""
        account_passkey_id = await self.find_deletable_passkey_id(
            account_access, account_passkey_public_id=account_passkey_public_id
        )
        return await self.account_service.create_fresh_passkey_check_options(
            account_access,
            purpose=ChallengePurpose.DELETE_PASSKEY,
            requested_change_digest=self.hash_passkey_deletion(account_passkey_id),
        )

    async def delete_passkey(
        self, account_access: AccountAccess, *, account_passkey_public_id: str, credential_json: dict[str, JsonValue]
    ) -> None:
        """Deletes the passkey (its sessions end with it) once a ``delete_passkey`` check made for this account and
        this passkey verifies. The limits are checked before the passkey check, and again after it under the account row lock
        the check takes, so two deletions at once never leave the account without a passkey. The caller records the
        account event in the same transaction."""
        account_passkey_id = await self.find_deletable_passkey_id(
            account_access, account_passkey_public_id=account_passkey_public_id
        )
        await self.account_service.verify_fresh_passkey_check(
            account_access,
            purpose=ChallengePurpose.DELETE_PASSKEY,
            credential_json=credential_json,
            requested_change_digest=self.hash_passkey_deletion(account_passkey_id),
        )
        await self.find_deletable_passkey_id(account_access, account_passkey_public_id=account_passkey_public_id)
        if not await self.repository.delete_account_passkey(account_passkey_id, account_id=account_access.account_id):
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.ACCOUNT_PASSKEY_NOT_FOUND)
        logger.info(
            "Account passkey deleted; its sessions ended",
            account_id=account_access.account_id,
            account_passkey_id=account_passkey_id,
        )

    async def mint_passkey_enrollment_link(self, username: str, *, lifetime: timedelta) -> SecretStr:
        """The whole link, to give to the account's owner; it replaces the account's unused ones."""
        if (account := await self.repository.find_account_by_username(username.lower())) is None:
            raise ValueError(f"no account is called {username.lower()}")
        token = secrets.token_urlsafe(PASSKEY_ENROLLMENT_TOKEN_RANDOM_BYTES)
        enrollment_link = await self.repository.replace_unused_passkey_enrollment_links(
            AccountPasskeyEnrollmentLink(
                account_id=account.id,
                token_hash=self.account_service.hash_secret_token(token),
                expires_at=datetime.now(UTC) + lifetime,
            )
        )
        logger.info(
            "Operator minted a one-time passkey enrollment link",
            account_id=account.id,
            passkey_enrollment_link_id=enrollment_link.id,
        )
        return SecretStr(f"{self.account_service.expected_origin}{PASSKEY_ENROLLMENT_LINK_PATH}#{token}")

    async def find_usable_link(self, token: SecretStr, *, lock: bool) -> AccountPasskeyEnrollmentLink:
        token_text = token.get_secret_value()
        enrollment_link = (
            await self.repository.find_passkey_enrollment_link(
                self.account_service.hash_secret_token(token_text), lock=lock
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
        if (account := await self.repository.find_account(enrollment_link.account_id)) is None:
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
    ) -> tuple[AccountAccess, SecretStr]:
        """Adds the passkey once its ``enroll_passkey`` challenge for this link verifies, marks the link used and
        signs the browser in: the account and the new session's token. The caller records the account event in the same
        transaction."""
        enrollment_link = await self.find_usable_link(token, lock=True)
        challenge, challenge_row = await self.account_service.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.ENROLL_PASSKEY
        )
        if (
            challenge_row.account_id != enrollment_link.account_id
            or challenge_row.requested_change_digest != enrollment_link.token_hash
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        if (account := await self.repository.find_account(enrollment_link.account_id)) is None:
            raise HTTPException(
                status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.PASSKEY_ENROLLMENT_LINK_NOT_FOUND
            )
        verified_registration, transports = self.account_service.verify_new_passkey(
            credential_json, challenge=challenge
        )
        account_passkey = await self.account_service.insert_verified_passkey(
            verified_registration, transports=transports, account_id=account.id, label=label
        )
        await self.repository.mark_passkey_enrollment_link_used(enrollment_link.id, used_at=datetime.now(UTC))
        logger.info(
            "Passkey added to an account through a one-time enrollment link",
            account_id=account.id,
            account_passkey_id=account_passkey.id,
            passkey_enrollment_link_id=enrollment_link.id,
        )
        return await self.account_service.start_account_session(account, account_passkey=account_passkey)
