"""The /settings steps that make an API token and set the webhook behind the virtual authenticator's passkey, for the
fork e2e's scenarios that need an account's own server."""

import re
from urllib.parse import urlsplit

from playwright.async_api import Page, expect

PASSKEY_STEP_TIMEOUT_MILLISECONDS = 30_000


class AccountSettingsPage:
    """/settings of a signed-in account, already open in ``page``. Each row opens a sheet of its own."""

    def __init__(self, page: Page) -> None:
        self.page = page

    async def close_sheet(self) -> None:
        """Closes the open /settings sheet (Escape closes its Dialog or Drawer) so the next row can open its own."""
        await self.page.keyboard.press("Escape")
        await expect(self.page.get_by_role("dialog")).to_have_count(0)

    async def make_api_token(self) -> str:
        """Opens the API tokens row's sheet and makes a token there; the sheet stays open on the list."""
        await self.page.click("#settings_api_tokens_row")
        await self.page.click("#settings_create_api_token_button")
        await self.page.fill("#settings_api_token_name_input", "e2e server")
        await self.page.click("#settings_confirm_api_token_button")
        created_api_token = self.page.locator("#settings_created_api_token")
        await expect(created_api_token).to_contain_text("pay_tok_", timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
        token_match = re.search(r"pay_tok_[A-Za-z0-9_-]+", await created_api_token.inner_text())
        if token_match is None:
            raise AssertionError("settings showed no pay_tok_ token")
        await self.page.click("#settings_api_token_done_button")
        await expect(self.page.get_by_test_id("settings_api_token_row")).to_have_count(1)
        return token_match.group(0)

    async def set_webhook(self, webhook_url: str) -> str:
        """Opens the Webhook row's sheet and sets the URL there; the sheet stays open on the webhook. Returns the
        webhook's secret."""
        await self.page.click("#settings_webhook_row")
        await self.page.click("#settings_set_webhook_button")
        await self.page.fill("#settings_webhook_url_input", webhook_url)
        await self.page.click("#settings_confirm_webhook_button")
        webhook_secret = self.page.locator("#settings_webhook_secret")
        await expect(webhook_secret).to_contain_text("whsec_", timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
        secret_match = re.search(r"whsec_[A-Za-z0-9+/=]+", await webhook_secret.inner_text())
        if secret_match is None:
            raise AssertionError("settings showed no whsec_ secret")
        await self.page.click("#settings_webhook_secret_done_button")
        await expect(self.page.locator("#settings_webhook_url")).to_contain_text(str(urlsplit(webhook_url).hostname))
        return secret_match.group(0)
