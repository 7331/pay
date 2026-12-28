from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.monero_wallets.repository import MoneroWalletRepository


class ActiveMoneroWalletChainsService:
    """The Monero chains an account can be paid on. Reading them needs no sidecar, so it is not part of
    ``MoneroWalletService``."""

    def __init__(self, session: AsyncSession) -> None:
        self.repository = MoneroWalletRepository(session=session)

    async def list_chain_keys(self, account_id: int) -> frozenset[str]:
        """The Monero chains on which the account has an active wallet: the ones its accepted coins list XMR on
        (``AccountPreferencesService.resolve_accepted_asset_symbols_by_chain``)."""
        return frozenset(await self.repository.list_active_wallet_chain_keys(account_id))
