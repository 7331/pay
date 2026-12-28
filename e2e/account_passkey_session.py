"""Account sign-up for the e2e scripts (PLAN.md sections 7 and 12): account routes take only the passkey session
cookie, so a run signs up the way a person does. It opens `/` in Chromium with a CDP virtual authenticator
(https://chromedevtools.github.io/devtools-protocol/tot/WebAuthn/), opens the sign-up form under "New here?" in
the account sheet, fills it (username and payout address), makes the passkey, waits for the top bar to show the
username and hands back the session cookie's token. The token is never printed.

Used by e2e/fork_stack.py, and by e2e/run_live_flow.sh as a command:

    uv run --project backend python e2e/account_passkey_session.py --public-base-url https://pay.7331.org \\
        --username live_e2e_1234 --payout-address 0x... --session-token-file <mode-600 file> --through-local-caddy

Sign-up screens out data-centre addresses, and this host is one, so a live run's Chromium reaches
production through the host's own Caddy (``--through-local-caddy``): the public host name resolves to 127.0.0.1, the
API sees a private peer and skips the lookup by design, and the Cloudflare origin certificate Caddy serves there is
not publicly trusted, so certificate errors are ignored for this one throwaway browser.
"""

import argparse
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, CDPSession, Page, async_playwright, expect
import uvloop

ACCOUNT_SESSION_COOKIE_NAME = "__Host-pay_account_session"
SIGN_IN_TIMEOUT_MILLISECONDS = 30_000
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

    async def add_virtual_authenticator(self, page: Page) -> CDPSession:
        """Gives the page's target a virtual authenticator; keep the returned session open while the page signs in."""
        cdp_session = await page.context.new_cdp_session(page)
        await cdp_session.send("WebAuthn.enable")
        await cdp_session.send("WebAuthn.addVirtualAuthenticator", {"options": VIRTUAL_AUTHENTICATOR_OPTIONS})
        return cdp_session

    async def sign_up_on_page(self, page: Page, *, username: str, payout_address: str) -> str:
        """Signs up in the account sheet on `/` of a page that has a virtual authenticator and waits for the top bar to
        show "@username" (the sheet closes once signed in); returns the session cookie's token."""
        await page.goto(f"{self.public_base_url}/")
        await page.click("#account_sheet_trigger")
        await page.click("#show_sign_up_form_button")
        await page.fill("#sign_up_username_input", username)
        await page.fill("#sign_up_payout_address_input", payout_address)
        await page.click("#sign_up_button")
        await expect(page.locator("#account_sheet_trigger")).to_have_text(
            f"@{username.lower()}", timeout=SIGN_IN_TIMEOUT_MILLISECONDS
        )
        return await self.read_session_token(page.context)

    async def sign_up_in_new_browser(
        self, *, username: str, payout_address: str, through_local_caddy: bool = False
    ) -> str:
        """Signs up in a throwaway headless Chromium; returns the session cookie's token."""
        host_name = urlsplit(self.public_base_url).hostname
        launch_arguments = [f"--host-resolver-rules=MAP {host_name} 127.0.0.1"] if through_local_caddy else []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True, args=launch_arguments)
            try:
                browser_context = await browser.new_context(ignore_https_errors=through_local_caddy)
                page = await browser_context.new_page()
                await self.add_virtual_authenticator(page)
                return await self.sign_up_on_page(page, username=username, payout_address=payout_address)
            finally:
                await browser.close()

    async def read_session_token(self, browser_context: BrowserContext) -> str:
        for cookie in await browser_context.cookies():
            if cookie.get("name") == ACCOUNT_SESSION_COOKIE_NAME:
                return cookie.get("value", "")
        raise AssertionError("no account session cookie after signing up")

    def build_request_headers(self, session_token: str) -> dict[str, str]:
        """What an e2e HTTP client sends on account routes: the session cookie, and the Origin a change needs."""
        return {"Cookie": f"{ACCOUNT_SESSION_COOKIE_NAME}={session_token}", "Origin": self.public_base_url}

    async def sign_in_browser_context(self, browser_context: BrowserContext, *, session_token: str) -> None:
        """Every page the context opens from now on is signed in as the account."""
        # Chromium refuses a `__Host-` cookie set by url on http://localhost; host-only by domain and path works.
        await browser_context.add_cookies([{
            "name": ACCOUNT_SESSION_COOKIE_NAME, "value": session_token,
            "domain": str(urlsplit(self.public_base_url).hostname), "path": "/", "secure": True, "httpOnly": True,
            "sameSite": "Strict",
        }])  # fmt: skip


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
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
