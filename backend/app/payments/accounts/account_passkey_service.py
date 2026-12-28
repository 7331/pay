"""The passkeys you see in ``/settings``: list, rename, add and delete (PLAN.md section 7). Adding and deleting need a
fresh passkey check, because a thief who adds a passkey keeps the account after the stolen session ends
(https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html). The check for a delete is bound to
that one passkey, and the last passkey always stays."""

import hashlib
from http import HTTPStatus

from fastapi import HTTPException
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.accounts.enums import AccountErrorCode, ChallengePurpose
from app.payments.accounts.models import AccountAccess, AccountPasskeySummary
from app.payments.accounts.repository import AccountRepository
from app.payments.accounts.service import AccountService
from app.payments.accounts.tables import AccountPasskey
from app.payments.chains.service import ChainsService

logger = structlog.get_logger(__name__)


class AccountPasskeyService:
    def __init__(self, session: AsyncSession, *, public_base_url: str, chains_service: ChainsService) -> None:
        self.repository = AccountRepository(session=session)
        self.account_service = AccountService(session, public_base_url=public_base_url, chains_service=chains_service)

    def hash_passkey_deletion(self, account_passkey_id: int) -> str:
        """What a ``delete_passkey`` challenge approves: SHA-256 hex of ``account_passkey|<id>``."""
        return hashlib.sha256(f"account_passkey|{account_passkey_id}".encode()).hexdigest()

    def summarize_account_passkey(
        self, account_passkey: AccountPasskey, *, current_session_passkey_id: int | None
    ) -> AccountPasskeySummary:
        return AccountPasskeySummary(
            account_passkey_public_id=account_passkey.public_id,
            label=account_passkey.label,
            created_at=account_passkey.created_at,
            last_used_at=account_passkey.last_used_at,
            is_current_session=account_passkey.id == current_session_passkey_id,
        )

    async def list_passkeys(self, account_access: AccountAccess) -> list[AccountPasskeySummary]:
        return [
            self.summarize_account_passkey(
                account_passkey, current_session_passkey_id=account_access.account_passkey_id
            )
            for account_passkey in await self.repository.list_account_passkeys(account_access.account_id)
        ]

    async def rename_passkey(
        self, account_access: AccountAccess, *, account_passkey_public_id: str, label: str
    ) -> AccountPasskeySummary:
        account_passkey = await self.repository.update_account_passkey_label(
            account_passkey_public_id, account_id=account_access.account_id, label=label.strip()
        )
        if account_passkey is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.ACCOUNT_PASSKEY_NOT_FOUND)
        return self.summarize_account_passkey(
            account_passkey, current_session_passkey_id=account_access.account_passkey_id
        )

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
    ) -> AccountPasskeySummary:
        """Adds the passkey made for an ``add_passkey`` challenge of this account. The caller records the account
        event in the same transaction."""
        challenge, challenge_row = await self.account_service.consume_signed_challenge(
            credential_json, purpose=ChallengePurpose.ADD_PASSKEY
        )
        if challenge_row.account_id != account_access.account_id:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED)
        verified_registration = self.account_service.verify_new_passkey(credential_json, challenge=challenge)
        account_passkey = await self.account_service.insert_verified_passkey(
            verified_registration,
            credential_json=credential_json,
            account_id=account_access.account_id,
            label=label,
        )
        logger.info(
            "Passkey added to an account", account_id=account_access.account_id, account_passkey_id=account_passkey.id
        )
        return self.summarize_account_passkey(
            account_passkey, current_session_passkey_id=account_access.account_passkey_id
        )

    async def find_deletable_passkey_id(self, account_access: AccountAccess, *, account_passkey_public_id: str) -> int:
        """The internal id of a passkey this account may delete. Its last one can't be, or nobody could sign in."""
        account_passkeys = await self.repository.list_account_passkeys(account_access.account_id)
        account_passkey_id = next(
            (
                account_passkey.id
                for account_passkey in account_passkeys
                if account_passkey.public_id == account_passkey_public_id
            ),
            None,
        )
        if account_passkey_id is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.ACCOUNT_PASSKEY_NOT_FOUND)
        if len(account_passkeys) <= 1:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.LAST_PASSKEY)
        return account_passkey_id

    async def create_delete_passkey_options(
        self, account_access: AccountAccess, *, account_passkey_public_id: str
    ) -> dict[str, JsonValue]:
        """Fresh passkey check options approving the deletion of this one passkey; refused up front for one the
        account does not hold and for its last."""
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
