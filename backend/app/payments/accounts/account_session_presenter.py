from app.payments.accounts.models import (
    AccountAccess,
    AccountChainSettingsResponse,
    AccountSessionResponse,
    StartedAccountSession,
)
from app.payments.chains.service import ChainsService


class AccountSessionPresenter:
    """Builds the signed-in account as the session, sign-up and settings routes answer it, with every enabled network's
    settings."""

    def __init__(self, *, chains_service: ChainsService) -> None:
        self.chains_service = chains_service

    def present_account_session(self, account: AccountAccess | StartedAccountSession) -> AccountSessionResponse:
        return AccountSessionResponse(
            username=account.username,
            payout_address=account.payout_address,
            chain_settings={
                chain.key: AccountChainSettingsResponse(
                    accepted_assets=account.accepted_asset_symbols_by_chain.get(chain.key),
                    underpayment_tolerance_percent=account.accuracy_percent_by_chain.get(chain.key),
                    invoice_lifetime_seconds=account.invoice_lifetime_seconds_by_chain.get(chain.key),
                    required_confirmations=account.confirmations_final_by_chain.get(chain.key),
                )
                for chain in self.chains_service.chains
            },
            support_contact=account.support_contact,
        )
