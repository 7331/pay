from app.payments.accounts.models import AccountAccess


class AccountAccessUpdater:
    """Copies a request's ``AccountAccess`` with what the request just saved, for the session view it answers."""

    # Keyword constructors, not model_copy(update=...), which neither ty nor Pydantic checks (semgrep
    # no-model-copy-update).
    def replace_payout_address(self, account_access: AccountAccess, *, payout_address: str) -> AccountAccess:
        """The same access after a payout address change."""
        return AccountAccess(
            account_id=account_access.account_id,
            username=account_access.username,
            payout_address=payout_address,
            account_session_id=account_access.account_session_id,
            account_passkey_id=account_access.account_passkey_id,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=account_access.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=account_access.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=account_access.accuracy_percent_by_chain,
            support_contact=account_access.support_contact,
        )

    def replace_accepted_asset_symbols_by_chain(
        self, account_access: AccountAccess, *, accepted_asset_symbols_by_chain: dict[str, list[str]]
    ) -> AccountAccess:
        """The same access after the accepted coins were saved."""
        return AccountAccess(
            account_id=account_access.account_id,
            username=account_access.username,
            payout_address=account_access.payout_address,
            account_session_id=account_access.account_session_id,
            account_passkey_id=account_access.account_passkey_id,
            accepted_asset_symbols_by_chain=accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=account_access.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=account_access.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=account_access.accuracy_percent_by_chain,
            support_contact=account_access.support_contact,
        )

    def replace_confirmations_final_by_chain(
        self, account_access: AccountAccess, *, confirmations_final_by_chain: dict[str, int]
    ) -> AccountAccess:
        """The same access after the XMR confirmations were saved."""
        return AccountAccess(
            account_id=account_access.account_id,
            username=account_access.username,
            payout_address=account_access.payout_address,
            account_session_id=account_access.account_session_id,
            account_passkey_id=account_access.account_passkey_id,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=account_access.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=account_access.accuracy_percent_by_chain,
            support_contact=account_access.support_contact,
        )

    def replace_invoice_payment_terms_by_chain(
        self,
        account_access: AccountAccess,
        *,
        invoice_lifetime_seconds_by_chain: dict[str, int],
        accuracy_percent_by_chain: dict[str, str],
    ) -> AccountAccess:
        """The same access after the per-chain payment windows and shortfalls were saved."""
        return AccountAccess(
            account_id=account_access.account_id,
            username=account_access.username,
            payout_address=account_access.payout_address,
            account_session_id=account_access.account_session_id,
            account_passkey_id=account_access.account_passkey_id,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=account_access.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=accuracy_percent_by_chain,
            support_contact=account_access.support_contact,
        )

    def replace_support_contact(self, account_access: AccountAccess, *, support_contact: str | None) -> AccountAccess:
        """The same access after the support contact was saved."""
        return AccountAccess(
            account_id=account_access.account_id,
            username=account_access.username,
            payout_address=account_access.payout_address,
            account_session_id=account_access.account_session_id,
            account_passkey_id=account_access.account_passkey_id,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
            confirmations_final_by_chain=account_access.confirmations_final_by_chain,
            invoice_lifetime_seconds_by_chain=account_access.invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=account_access.accuracy_percent_by_chain,
            support_contact=support_contact,
        )
