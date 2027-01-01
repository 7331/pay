"""What an account saves for its invoices: starting coins, payment window, accepted shortfall, Monero confirmations and
the support contact. What you never set falls back to the chain's or the server's default."""

from collections.abc import Mapping
from decimal import Decimal
from http import HTTPStatus
import re
from urllib.parse import quote, urlsplit

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.accounts.enums import AccountErrorCode, SupportContactKind
from app.payments.accounts.models import (
    AccountAccess,
    AccountChainSettingsRequest,
    AccountChainSettingsResponse,
    AccountSessionResponse,
    InvoiceSellerSupportContact,
    UpdateAccountRequest,
)
from app.payments.accounts.repository import AccountRepository
from app.payments.chains.chain_facts_service import list_default_accepted_asset_symbols, order_accepted_asset_symbols
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.service import ChainsService
from app.payments.monero_wallets.active_wallet_chains_service import ActiveMoneroWalletChainsService
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.shared.decimal_amount_formatter import format_decimal_text

logger = structlog.get_logger(__name__)


class AccountPreferencesService:
    def __init__(self, session: AsyncSession, *, chains_service: ChainsService) -> None:
        self.repository = AccountRepository(session=session)
        self.chains_service = chains_service

    def present_account_session(self, account_access: AccountAccess) -> AccountSessionResponse:
        """The signed-in account as the session, sign-up and settings routes answer it, with every enabled network's
        settings."""
        return AccountSessionResponse(
            username=account_access.username,
            payout_address=account_access.payout_address,
            chain_settings={
                chain.key: AccountChainSettingsResponse(
                    accepted_assets=account_access.accepted_asset_symbols_by_chain.get(chain.key),
                    underpayment_tolerance_percent=account_access.accuracy_percent_by_chain.get(chain.key),
                    invoice_lifetime_seconds=account_access.invoice_lifetime_seconds_by_chain.get(chain.key),
                    required_confirmations=account_access.confirmations_final_by_chain.get(chain.key),
                )
                for chain in self.chains_service.chains
            },
            support_contact=account_access.support_contact,
        )

    async def save_account_settings(
        self, account_access: AccountAccess, *, update_request: UpdateAccountRequest
    ) -> AccountSessionResponse:
        """Saves the settings the request names (one a network names as null goes back to the server's default); answers
        the account with them. All of it is saved in the caller's transaction, so one error rolls the rest back."""
        if (
            "support_contact" in update_request.model_fields_set
            and update_request.support_contact
            and self.parse_support_contact(update_request.support_contact) is None
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.SUPPORT_CONTACT_INVALID)
        if update_request.chain_settings is not None:
            await self.save_chain_settings(account_access, settings_by_chain=update_request.chain_settings)
        if "support_contact" in update_request.model_fields_set:
            await self.save_support_contact(account_access, support_contact=update_request.support_contact)
        return self.present_account_session(account_access)

    async def save_chain_settings(
        self, account_access: AccountAccess, *, settings_by_chain: dict[str, AccountChainSettingsRequest]
    ) -> None:
        for chain_key in settings_by_chain:
            self.chains_service.get_chain(chain_key)
        confirmations_final_by_chain = {
            chain_key: chain_settings.required_confirmations
            for chain_key, chain_settings in settings_by_chain.items()
            if "required_confirmations" in chain_settings.model_fields_set
        }
        monero_chain_keys = {chain.key for chain in self.chains_service.monero_chains}
        if confirmations_final_by_chain and not confirmations_final_by_chain.keys() <= monero_chain_keys:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)
        if accepted_asset_symbols_by_chain := {
            chain_key: chain_settings.accepted_assets
            for chain_key, chain_settings in settings_by_chain.items()
            if "accepted_assets" in chain_settings.model_fields_set
        }:
            await self.save_accepted_asset_symbols(
                account_access, accepted_asset_symbols_by_chain=accepted_asset_symbols_by_chain
            )
        if confirmations_final_by_chain:
            await self.save_confirmations_final_by_chain(
                account_access, confirmations_final_by_chain=confirmations_final_by_chain
            )
        invoice_lifetime_seconds_by_chain = {
            chain_key: chain_settings.invoice_lifetime_seconds
            for chain_key, chain_settings in settings_by_chain.items()
            if "invoice_lifetime_seconds" in chain_settings.model_fields_set
        }
        accuracy_percent_by_chain = {
            chain_key: chain_settings.underpayment_tolerance_percent
            for chain_key, chain_settings in settings_by_chain.items()
            if "underpayment_tolerance_percent" in chain_settings.model_fields_set
        }
        if invoice_lifetime_seconds_by_chain or accuracy_percent_by_chain:
            await self.save_invoice_payment_terms_by_chain(
                account_access,
                invoice_lifetime_seconds_by_chain=invoice_lifetime_seconds_by_chain,
                accuracy_percent_by_chain=accuracy_percent_by_chain,
            )

    async def resolve_accepted_asset_symbols_by_chain(
        self, account_id: int, *, saved_by_chain: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        """Every enabled chain's starting coins: the saved ones the chain still lists, in its order, else its defaults;
        none on a chain the account turned off, which is saved as an empty list. A saved chain that is not enabled here
        is left out (kept in the row), and so is a Monero chain the account has no active wallet on: XMR invoices need
        one, so XMR is never offered without it. The wallet read runs only while a Monero chain is enabled."""
        chain_keys_without_wallet: set[str] = set()
        if monero_chains := self.chains_service.monero_chains:
            chain_keys_without_wallet = {chain.key for chain in monero_chains} - await ActiveMoneroWalletChainsService(
                self.repository.session
            ).list_chain_keys(account_id)
        resolved_by_chain: dict[str, list[str]] = {}
        for chain in self.chains_service.chains:
            if chain.key in chain_keys_without_wallet:
                continue
            default_symbols = list_default_accepted_asset_symbols(chain)
            if (saved_symbols := saved_by_chain.get(chain.key)) is None:
                resolved_by_chain[chain.key] = default_symbols
                continue
            listed_symbols = order_accepted_asset_symbols(chain, asset_symbols=saved_symbols)
            # Saved coins the chain no longer lists never turn it off.
            resolved_by_chain[chain.key] = default_symbols if saved_symbols and not listed_symbols else listed_symbols
        return resolved_by_chain

    async def save_accepted_asset_symbols(
        self, account_access: AccountAccess, *, accepted_asset_symbols_by_chain: dict[str, list[str]]
    ) -> None:
        """Saves the named chains' coins as the account's starting ticks (an unknown symbol is 400); no coin turns the
        chain off."""
        normalized_by_chain: dict[str, list[str]] = {}
        for chain_key, asset_symbols in accepted_asset_symbols_by_chain.items():
            chain = self.chains_service.get_chain(chain_key)
            # Only a Monero chain the account has no wallet on has no starting coins.
            if chain.key not in account_access.accepted_asset_symbols_by_chain:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=MoneroWalletErrorCode.MONERO_WALLET_MISSING
                )
            for asset_symbol in asset_symbols:
                self.chains_service.get_asset(chain.key, symbol=asset_symbol)
            normalized_by_chain[chain.key] = order_accepted_asset_symbols(chain, asset_symbols=asset_symbols)
        await self.repository.merge_accepted_asset_symbols(
            account_access.account_id, accepted_asset_symbols_by_chain=normalized_by_chain
        )
        account_access.accepted_asset_symbols_by_chain |= normalized_by_chain
        logger.info(
            "Account's starting coins saved",
            account_id=account_access.account_id,
            chain_keys=sorted(normalized_by_chain),
        )

    async def save_confirmations_final_by_chain(
        self, account_access: AccountAccess, *, confirmations_final_by_chain: dict[str, int | None]
    ) -> None:
        """Saves the named Monero chains' counts (a chain of another kind is 400); a `null` clears the chain's saved
        count back to the chain default."""
        monero_chain_keys = {chain.key for chain in self.chains_service.monero_chains}
        if not confirmations_final_by_chain.keys() <= monero_chain_keys:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)
        await self.repository.merge_confirmations_final_by_chain(
            account_access.account_id, confirmations_final_by_chain=confirmations_final_by_chain
        )
        account_access.confirmations_final_by_chain = self.merge_saved_values(
            account_access.confirmations_final_by_chain, changes_by_chain=confirmations_final_by_chain
        )
        logger.info(
            "Account's confirmations before an XMR payment counts final saved",
            account_id=account_access.account_id,
            chain_keys=sorted(confirmations_final_by_chain),
        )

    def merge_saved_values[SavedValue](
        self, saved_by_chain: dict[str, SavedValue], *, changes_by_chain: Mapping[str, SavedValue | None]
    ) -> dict[str, SavedValue]:
        """The saved values after a save, where a `null` cleared one."""
        merged_by_chain: dict[str, SavedValue | None] = {**saved_by_chain, **changes_by_chain}
        return {chain_key: value for chain_key, value in merged_by_chain.items() if value is not None}

    async def find_saved_confirmations_final_by_chain(self, account_id: int) -> dict[str, int]:
        """The account's saved counts as saved, for an invoice's creation: the caller decides the chain default."""
        return await self.repository.find_confirmations_final_by_chain(account_id)

    def resolve_saved_values_of_enabled_chains[SavedValue](
        self, saved_by_chain: dict[str, SavedValue]
    ) -> dict[str, SavedValue]:
        """The saved values of the chains enabled here, in their order; a chain left out (or saved but not enabled
        here, kept in the row) stands at the server's default."""
        return {
            chain.key: saved_by_chain[chain.key] for chain in self.chains_service.chains if chain.key in saved_by_chain
        }

    async def save_invoice_payment_terms_by_chain(
        self,
        account_access: AccountAccess,
        *,
        invoice_lifetime_seconds_by_chain: dict[str, int | None],
        accuracy_percent_by_chain: dict[str, Decimal | None],
    ) -> None:
        """Saves the named chains' payment windows and shortfalls (the request checked their bounds); a `null` clears
        the chain's back to the server's default."""
        accuracy_percent_text_by_chain = {
            chain_key: format_decimal_text(accuracy_percent) if accuracy_percent is not None else None
            for chain_key, accuracy_percent in accuracy_percent_by_chain.items()
        }
        await self.repository.merge_invoice_payment_terms_by_chain(
            account_access.account_id,
            invoice_lifetime_seconds_by_chain=invoice_lifetime_seconds_by_chain,
            accuracy_percent_by_chain=accuracy_percent_text_by_chain,
        )
        account_access.invoice_lifetime_seconds_by_chain = self.merge_saved_values(
            account_access.invoice_lifetime_seconds_by_chain, changes_by_chain=invoice_lifetime_seconds_by_chain
        )
        account_access.accuracy_percent_by_chain = self.merge_saved_values(
            account_access.accuracy_percent_by_chain, changes_by_chain=accuracy_percent_text_by_chain
        )
        logger.info(
            "Account's per-chain payment window and accepted shortfall saved",
            account_id=account_access.account_id,
            chain_keys=sorted({*invoice_lifetime_seconds_by_chain, *accuracy_percent_text_by_chain}),
        )

    async def find_saved_invoice_payment_terms_by_chain(
        self, account_id: int
    ) -> tuple[dict[str, int], dict[str, Decimal]]:
        """The account's saved payment windows and shortfalls as saved, for an invoice's creation: the caller decides
        the server default."""
        (
            saved_lifetime_seconds_by_chain,
            saved_accuracy_percent_by_chain,
        ) = await self.repository.find_invoice_payment_terms_by_chain(account_id)
        return saved_lifetime_seconds_by_chain, {
            chain_key: Decimal(accuracy_percent_text)
            for chain_key, accuracy_percent_text in saved_accuracy_percent_by_chain.items()
        }

    def parse_https_support_link(self, support_contact: str) -> InvoiceSellerSupportContact | None:
        """An https link with a dotted host and no user info, spaces or control characters; else None."""
        if not support_contact.startswith("https://") or any(
            character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in support_contact
        ):
            return None
        try:
            parts = urlsplit(support_contact)
        except ValueError:
            return None
        if (
            (hostname := parts.hostname) is None
            or "." not in hostname
            or parts.username is not None
            or parts.password is not None
        ):
            return None
        return InvoiceSellerSupportContact(
            kind=SupportContactKind.URL,
            display_text=support_contact.removeprefix("https://").rstrip("/"),
            href=support_contact,
        )

    def parse_support_contact(
        self,
        support_contact: str,
        *,
        # A Telegram username: 5 to 32 of a-z, 0-9 and _.
        telegram_handle_pattern: re.Pattern[str] = re.compile(r"@([A-Za-z0-9_]{5,32})"),
        # HTML's "valid email address" (https://html.spec.whatwg.org/multipage/input.html#valid-e-mail-address), with at
        # least one dot in the domain.
        email_address_pattern: re.Pattern[str] = re.compile(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+"
        ),
    ) -> InvoiceSellerSupportContact | None:
        """How payer pages show and link a saved support contact; None when it is none of the three kinds."""
        if telegram_match := telegram_handle_pattern.fullmatch(support_contact):
            telegram_username = telegram_match.group(1)
            return InvoiceSellerSupportContact(
                kind=SupportContactKind.TELEGRAM,
                display_text=f"@{telegram_username}",
                href=f"https://t.me/{telegram_username}",
            )
        if email_address_pattern.fullmatch(support_contact):
            # Every character but @ outside the URL-unreserved set is percent-encoded (RFC 6068), so `?` or `&` in a
            # local part can never add headers to the mailto: link.
            return InvoiceSellerSupportContact(
                kind=SupportContactKind.EMAIL,
                display_text=support_contact,
                href=f"mailto:{quote(support_contact, safe='@')}",
            )
        return self.parse_https_support_link(support_contact)

    async def save_support_contact(self, account_access: AccountAccess, *, support_contact: str | None) -> None:
        """Saves the contact as typed; an empty one clears it, and one of no kind we can link is 400."""
        if support_contact and self.parse_support_contact(support_contact) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=AccountErrorCode.SUPPORT_CONTACT_INVALID)
        account_access.support_contact = support_contact or None
        await self.repository.update_support_contact(
            account_access.account_id, support_contact=account_access.support_contact
        )
        logger.info(
            "Account's support contact saved",
            account_id=account_access.account_id,
            support_contact_set=account_access.support_contact is not None,
        )

    async def find_seller_support_contact(self, account_id: int | None) -> InvoiceSellerSupportContact | None:
        """The contact an invoice's payer sees: its account's, linked; None for a signed-out invoice or none set."""
        if account_id is None:
            return None
        if support_contact := await self.repository.find_support_contact(account_id):
            return self.parse_support_contact(support_contact)
        return None
