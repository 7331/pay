"""API tokens for an account's own server. Making one needs a fresh passkey check, so a stolen
session cannot. A token is shown once and we store only its SHA-256, which is enough for 32 random bytes nobody can
guess."""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import re
import secrets

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
import structlog

from app.payments.accounts.enums import AccountErrorCode, ChallengePurpose
from app.payments.accounts.models import (
    AccountAccess,
    AccountAPITokenAccess,
    AccountAPITokenResponse,
    CreatedAccountAPITokenResponse,
)
from app.payments.accounts.service import AccountService
from app.payments.accounts.tables import AccountAPIToken
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)

API_TOKEN_PREFIX = "pay_tok_"  # noqa: S105  # the format prefix, not a secret
API_TOKEN_RANDOM_BYTES = 32
# The prefix and at least 32 bytes of unpadded base64url; longer is accepted, so a future longer token still parses.
API_TOKEN_PATTERN = re.compile(r"pay_tok_[A-Za-z0-9_-]{43,128}")
MAXIMUM_API_TOKENS_PER_ACCOUNT = 20
LAST_USED_WRITE_INTERVAL = timedelta(minutes=1)


class AccountAPITokenService:
    def __init__(self, account_service: AccountService) -> None:
        self.account_service = account_service
        self.repository = account_service.repository

    async def create_api_token_options(self, account_access: AccountAccess) -> dict[str, JsonValue]:
        """Fresh passkey check options for a new token (an error up front when the account has the most it may)."""
        await self.raise_if_token_limit_is_reached(account_access.account_id)
        return await self.account_service.create_fresh_passkey_check_options(
            account_access, purpose=ChallengePurpose.CREATE_API_TOKEN
        )

    async def raise_if_token_limit_is_reached(self, account_id: int) -> None:
        if await self.repository.count_account_api_tokens(account_id) >= MAXIMUM_API_TOKENS_PER_ACCOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.TOO_MANY_API_TOKENS)

    async def create_api_token(
        self, account_access: AccountAccess, *, name: str, credential_json: dict[str, JsonValue]
    ) -> CreatedAccountAPITokenResponse:
        """A new token once the ``create_api_token`` passkey check verifies; its plaintext is in the answer only."""
        # Before the passkey check too, so the only thing left to fail after it is a creation that landed meanwhile.
        await self.raise_if_token_limit_is_reached(account_access.account_id)
        account, account_passkey = await self.account_service.verify_fresh_passkey_check(
            account_access, purpose=ChallengePurpose.CREATE_API_TOKEN, credential_json=credential_json
        )
        # Under the account row lock the check took, so two creations cannot both pass the limit.
        await self.raise_if_token_limit_is_reached(account.id)
        token = API_TOKEN_PREFIX + secrets.token_urlsafe(API_TOKEN_RANDOM_BYTES)
        account_api_token = await self.repository.insert_api_token(
            AccountAPIToken(account_id=account.id, name=name, token_hash=self.account_service.hash_secret_token(token))
        )
        logger.info(
            "API token created after a fresh passkey check",
            account_id=account.id,
            account_api_token_id=account_api_token.id,
            account_passkey_id=account_passkey.id,
        )
        return CreatedAccountAPITokenResponse(
            id=account_api_token.public_id,
            name=account_api_token.name,
            created_at=account_api_token.created_at,
            last_used_at=account_api_token.last_used_at,
            token=token,
        )

    async def list_api_tokens(self, account_access: AccountAccess) -> list[AccountAPITokenResponse]:
        return [
            AccountAPITokenResponse(
                id=account_api_token.public_id,
                name=account_api_token.name,
                created_at=account_api_token.created_at,
                last_used_at=account_api_token.last_used_at,
            )
            for account_api_token in await self.repository.list_account_api_tokens(account_access.account_id)
        ]

    async def revoke_api_token(self, account_access: AccountAccess, *, account_api_token_public_id: str) -> None:
        if (
            account_api_token_id := await self.repository.delete_account_api_token(
                account_api_token_public_id, account_id=account_access.account_id
            )
        ) is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=AccountErrorCode.API_TOKEN_NOT_FOUND)
        logger.info(
            "API token revoked", account_id=account_access.account_id, account_api_token_id=account_api_token_id
        )

    async def authenticate_api_token(self, api_token: SecretStr) -> AccountAPITokenAccess:
        """The account a bearer token stands for; 401 ``api_token_invalid`` when malformed, unknown or revoked."""
        token_text = api_token.get_secret_value()
        is_well_formed = API_TOKEN_PATTERN.fullmatch(token_text) is not None
        found = (
            await self.repository.find_api_token_with_account(self.account_service.hash_secret_token(token_text))
            if is_well_formed
            else None
        )
        if found is None:
            logger.warning(
                "A bearer request carried an API token that is malformed, unknown or revoked",
                reason="unknown" if is_well_formed else "malformed",
            )
            raise HTTPException(
                status_code=HTTPStatus.UNAUTHORIZED,
                detail=RequestErrorCode.API_TOKEN_INVALID,
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        account_api_token, account = found
        now = datetime.now(UTC)
        used_before = now - LAST_USED_WRITE_INTERVAL
        if account_api_token.last_used_at is None or account_api_token.last_used_at < used_before:
            await self.repository.record_api_token_use_committed(
                account_api_token.id, used_at=now, used_before=used_before
            )
        return AccountAPITokenAccess(
            account_id=account.id,
            payout_address=account.payout_address,
            account_api_token_id=account_api_token.id,
            accepted_asset_symbols_by_chain=(
                await self.account_service.account_preferences_service.resolve_accepted_asset_symbols_by_chain(
                    account.id, saved_by_chain=account.accepted_asset_symbols_by_chain
                )
            ),
        )

    async def find_api_token_account_id(self, api_token: SecretStr) -> int | None:
        """The rate limiter's read: the token's account, or None for a malformed, unknown or revoked one. No write."""
        token_text = api_token.get_secret_value()
        if not API_TOKEN_PATTERN.fullmatch(token_text):
            return None
        return await self.repository.find_api_token_account_id(self.account_service.hash_secret_token(token_text))
