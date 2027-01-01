"""Account sign-up for the e2e scripts, as a person does it: Chromium with a virtual authenticator
(https://chromedevtools.github.io/devtools-protocol/tot/WebAuthn/) signs up on `/` and hands back the session cookie's
token, which is never printed. run_live_flow.sh runs it as a command:

    uv run --project backend python e2e/stack/account_passkey_session.py --public-base-url https://pay.7331.org \
        --username live_e2e_1234 --payout-address 0x... --session-token-file <mode-600 file> --through-local-caddy
"""

import argparse
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, CDPSession, Page, async_playwright, expect
import uvloop

ACCOUNT_SESSION_COOKIE_NAME = "__Host-pay_account_session"
PASSKEY_STEP_TIMEOUT_MILLISECONDS = 30_000
# A platform authenticator that holds discoverable credentials and verifies the user on every request, with no prompt.
VIRTUAL_AUTHENTICATOR_OPTIONS = {
    "protocol": "ctap2",
    "transport": "internal",
    "hasResidentKey": True,
    "hasUserVerification": True,
    "isUserVerified": True,
    "automaticPresenceSimulation": True,
}


class AccountPasskeySession:
    """Signs accounts up on one gateway and presents their sessions to it."""

    def __init__(self, public_base_url: str) -> None:
        self.public_base_url = public_base_url

    async def add_virtual_authenticator(self, page: Page) -> tuple[CDPSession, str]:
        """Gives the page's target a virtual authenticator: the DevTools session it lives in, and its id."""
        cdp_session = await page.context.new_cdp_session(page)
        await cdp_session.send("WebAuthn.enable")
        added = await cdp_session.send("WebAuthn.addVirtualAuthenticator", {"options": VIRTUAL_AUTHENTICATOR_OPTIONS})
        return cdp_session, str(added["authenticatorId"])

    async def sign_up_on_page(self, page: Page, *, username: str, payout_address: str) -> str:
        """Signs up in the account sheet on `/`, with a virtual authenticator, and waits for the top bar to
        show "@username" (the sheet closes once signed in); returns the session cookie's token."""
        await self.add_virtual_authenticator(page)
        await page.goto(f"{self.public_base_url}/")
        await page.click("#account_sheet_trigger")
        await page.click("#show_sign_up_form_button")
        await page.fill("#sign_up_username_input", username)
        await page.fill("#sign_up_payout_address_input", payout_address)
        await page.click("#sign_up_button")
        await expect(page.locator("#account_sheet_trigger")).to_have_text(
            f"@{username.lower()}", timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS
        )
        return await self.read_session_token(page.context)

    async def sign_up_in_new_browser(
        self, *, username: str, payout_address: str, through_local_caddy: bool = False
    ) -> str:
        """Signs up in a throwaway headless Chromium; returns the session cookie's token."""
        async with self.open_new_account_page(
            username=username, payout_address=payout_address, through_local_caddy=through_local_caddy
        ) as page:
            return await self.read_session_token(page.context)

    @asynccontextmanager
    async def open_new_account_page(
        self, *, username: str, payout_address: str, through_local_caddy: bool = False
    ) -> AsyncGenerator[Page]:
        """The page of a throwaway headless Chromium on which a new account has just signed up."""
        host_name = urlsplit(self.public_base_url).hostname
        # Sign-up screens out data-centre addresses, and a live run's host is one. Through the host's own Caddy the API
        # sees a private peer and skips the lookup by design; the certificate served there is not publicly trusted.
        launch_arguments = [f"--host-resolver-rules=MAP {host_name} 127.0.0.1"] if through_local_caddy else []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True, args=launch_arguments)
            try:
                browser_context = await browser.new_context(ignore_https_errors=through_local_caddy)
                page = await browser_context.new_page()
                await self.sign_up_on_page(page, username=username, payout_address=payout_address)
                yield page
            finally:
                await browser.close()

    async def read_session_token(self, browser_context: BrowserContext) -> str:
        for cookie in await browser_context.cookies():
            if cookie.get("name") == ACCOUNT_SESSION_COOKIE_NAME:
                return cookie["value"]
        raise AssertionError("no account session cookie after signing up")

    def build_request_headers(self, session_token: str) -> dict[str, str]:
        """What an e2e HTTP client sends on account routes: the session cookie, and the Origin a change needs."""
        return {"Cookie": f"{ACCOUNT_SESSION_COOKIE_NAME}={session_token}", "Origin": self.public_base_url}

    async def sign_in_browser_context(self, browser_context: BrowserContext, *, session_token: str) -> None:
        """Every page the context opens from now on is signed in as the account."""
        # Chromium takes no `__Host-` cookie set by url on http://localhost; host-only by domain and path works.
        await browser_context.add_cookies([{
            "name": ACCOUNT_SESSION_COOKIE_NAME, "value": session_token,
            "domain": str(urlsplit(self.public_base_url).hostname), "path": "/", "secure": True, "httpOnly": True,
            "sameSite": "Strict",
        }])  # fmt: skip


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
        if (token_match := re.search(r"pay_tok_[A-Za-z0-9_-]+", await created_api_token.inner_text())) is None:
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
        if (secret_match := re.search(r"whsec_[A-Za-z0-9+/=]+", await webhook_secret.inner_text())) is None:
            raise AssertionError("settings showed no whsec_ secret")
        await self.page.click("#settings_webhook_secret_done_button")
        await expect(self.page.locator("#settings_webhook_url")).to_contain_text(str(urlsplit(webhook_url).hostname))
        return secret_match.group(0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Account sign-up for the e2e scripts, as a person does it: Chromium with a virtual authenticator"
    )
    parser.add_argument("--public-base-url", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--payout-address", required=True)
    parser.add_argument("--session-token-file", type=Path, required=True, help="written mode 600")
    parser.add_argument(
        "--through-local-caddy", action="store_true", help="reach the public host through this host's Caddy"
    )
    options = parser.parse_args()
    new_session_token = uvloop.run(
        AccountPasskeySession(options.public_base_url.rstrip("/")).sign_up_in_new_browser(
            username=options.username,
            payout_address=options.payout_address,
            through_local_caddy=options.through_local_caddy,
        )
    )
    options.session_token_file.touch(mode=0o600)
    options.session_token_file.write_text(new_session_token)
