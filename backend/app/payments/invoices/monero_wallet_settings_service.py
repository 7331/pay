"""The Monero wallet in ``/settings`` (PLAN.md sections 7 and 14). A change needs a passkey check bound to that one
wallet, run after every check that needs no lock, since it is used up either way. It lives in this domain because the
warning about unpaid subaddresses reads ``monero_payments``."""

import hashlib
from http import HTTPStatus

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.account_events.enums import AccountEventType
from app.payments.account_events.service import AccountEventService
from app.payments.accounts.enums import ChallengePurpose
from app.payments.accounts.models import AccountAccess
from app.payments.accounts.service import AccountService
from app.payments.chains.enums import ChainErrorCode, MoneroNetwork
from app.payments.invoices.models import (
    MoneroChainSummary,
    MoneroWallet,
    MoneroWalletSettingsResponse,
)
from app.payments.invoices.repository import InvoiceRepository
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.monero_wallets.lookahead_service import MoneroLookaheadService
from app.payments.monero_wallets.models import MoneroWalletValue
from app.payments.monero_wallets.service import MoneroWalletService

logger = structlog.get_logger(__name__)


class MoneroWalletSettingsService:
    def __init__(self, session: AsyncSession, *, wiring: InvoiceWiring) -> None:
        self.invoice_repository = InvoiceRepository(session=session)
        self.chains_service = wiring.chains_service
        self.monero_wallet_service = MoneroWalletService(
            session,
            chains_service=wiring.chains_service,
            monero_sidecar=wiring.monero_sidecar,
            private_view_key_encryption_key=wiring.monero_private_view_key_encryption_key,
        )
        self.account_service = AccountService(
            session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
        )
        self.account_event_service = AccountEventService(
            session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
        )

    async def find_last_received_subaddress_minor(self, monero_wallet_id: int) -> int:
        """What ``MoneroWalletService.allocate_invoice_subaddress_minor`` takes as ``last_received_minor``."""
        return await self.invoice_repository.find_last_received_subaddress_minor(monero_wallet_id)

    def list_monero_chain_summaries(self) -> list[MoneroChainSummary]:
        return [
            MoneroChainSummary(id=chain.key, name=chain.name, network=MoneroNetwork(chain.network))
            for chain in self.chains_service.monero_chains
        ]

    async def present_wallet_settings(self, wallet: MoneroWalletValue | None) -> MoneroWalletSettingsResponse:
        monero_wallet = None
        if wallet is not None:
            last_received_minor = await self.find_last_received_subaddress_minor(wallet.id)
            monero_wallet = MoneroWallet(
                chain_id=wallet.chain_key,
                primary_address=wallet.primary_address,
                network=wallet.network,
                confirmed_lookahead_minor_count=wallet.confirmed_lookahead_minor_count,
                unreceived_minor_gap=MoneroLookaheadService().count_unreceived_minors(
                    wallet, last_received_minor=last_received_minor
                ),
                has_lookahead_warning=MoneroLookaheadService().is_past_warning(
                    wallet, last_received_minor=last_received_minor
                ),
                created_at=wallet.created_at,
            )
        return MoneroWalletSettingsResponse(monero_chains=self.list_monero_chain_summaries(), wallet=monero_wallet)

    async def read_wallet_settings(self, account_id: int, *, chain_key: str | None) -> MoneroWalletSettingsResponse:
        """``chain_key`` left out: the first enabled Monero chain; with none enabled, no chains and no wallet."""
        if chain_key is None:
            monero_chains = self.chains_service.monero_chains
            if not monero_chains:
                return MoneroWalletSettingsResponse(monero_chains=[], wallet=None)
            chain_key = monero_chains[0].key
        self.chains_service.get_monero_chain(chain_key)
        return await self.present_wallet_settings(
            await self.monero_wallet_service.find_active_wallet(account_id, chain_key=chain_key)
        )

    async def create_change_options(
        self, account_access: AccountAccess, *, chain_key: str, primary_address: str
    ) -> dict[str, JsonValue]:
        """Passkey check options approving this one wallet. No Monero chain enabled here: 400 ``chain_not_enabled``,
        and no challenge is stored."""
        if not self.chains_service.monero_chains:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        self.chains_service.get_monero_chain(chain_key)
        return await self.account_service.create_fresh_passkey_check_options(
            account_access,
            purpose=ChallengePurpose.CHANGE_MONERO_WALLET,
            requested_change_digest=self.hash_wallet_change(chain_key, primary_address=primary_address),
        )

    async def set_wallet(
        self,
        account_access: AccountAccess,
        *,
        chain_key: str,
        primary_address: str,
        private_view_key: SecretStr,
        credential_json: dict[str, JsonValue],
    ) -> MoneroWalletSettingsResponse:
        """Sets the account's wallet of ``chain_key`` once the sidecar accepts the address and view key and the
        passkey check made for this wallet verifies, and records ``account.monero_wallet_set``. Invoices already made
        keep their wallet."""
        await self.monero_wallet_service.check_wallet_change(
            account_access.account_id,
            chain_key=chain_key,
            primary_address=primary_address,
            private_view_key=private_view_key,
        )
        await self.account_service.verify_fresh_passkey_check(
            account_access,
            purpose=ChallengePurpose.CHANGE_MONERO_WALLET,
            credential_json=credential_json,
            requested_change_digest=self.hash_wallet_change(chain_key, primary_address=primary_address),
        )
        wallet = await self.monero_wallet_service.save_checked_wallet(
            account_access.account_id,
            chain_key=chain_key,
            primary_address=primary_address,
            private_view_key=private_view_key,
        )
        await self.account_event_service.record_account_event(
            None,
            account_id=account_access.account_id,
            event_type=AccountEventType.MONERO_WALLET_SET,
            data={"chain_id": chain_key},
        )
        return await self.present_wallet_settings(wallet)

    async def confirm_lookahead(self, account_access: AccountAccess, *, chain_key: str) -> MoneroWalletSettingsResponse:
        return await self.present_wallet_settings(
            await self.monero_wallet_service.confirm_lookahead(account_access.account_id, chain_key=chain_key)
        )

    def hash_wallet_change(self, chain_key: str, *, primary_address: str) -> str:
        """What a ``change_monero`` challenge approves: SHA-256 hex of ``chain_key|primary_address``."""
        return hashlib.sha256(f"{chain_key}|{primary_address}".encode()).hexdigest()
