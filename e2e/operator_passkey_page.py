"""The operator account's passkeys, changed in a page of the fork e2e's browser."""

import re

from account_settings_page import PASSKEY_STEP_TIMEOUT_MILLISECONDS
from fork_stack import ForkStack
from json_documents import JsonDocuments
from playwright.async_api import CDPSession, Page, Route, expect


class OperatorPasskeyPage:
    """A browser page the operator's account signs in on with a new passkey, then changes its passkeys on /settings.
    ``cdp_session`` holds the page's one virtual authenticator, ``authenticator_id``."""

    def __init__(self, stack: ForkStack, *, page: Page, cdp_session: CDPSession, authenticator_id: str) -> None:
        self.page = page
        self.cdp_session = cdp_session
        self.authenticator_id = authenticator_id
        self.public_base_url = stack.addresses.public_base_url
        self.checks = stack.checks
        self.api = stack.api
        self.http_client = stack.http_client
        self.compose = stack.compose
        self.documents = JsonDocuments()

    async def enroll_by_link(self) -> None:
        """The operator's account lost its only passkey with the browser that signed it up: the operator mints an
        enrollment link from the shell and the page adds a passkey through it, which signs the page in on /settings."""
        session_reply = await self.http_client.get(f"{self.api.url}/sessions/current", headers=self.api.account_headers)
        self.checks.require(
            session_reply.status_code == 200, message=f"GET /sessions/current: {session_reply.status_code}"
        )
        exit_code, output = await self.compose.run_operator_cli(
            "mint-passkey-enrollment-link", session_reply.json()["username"]
        )
        self.checks.require(exit_code == 0, message=f"mint-passkey-enrollment-link exited {exit_code}")
        link_match = re.search(r"/enroll-passkey#([A-Za-z0-9_-]{43})", output)
        if link_match is None:
            raise AssertionError("mint-passkey-enrollment-link printed no link")
        await self.page.goto(f"{self.public_base_url}/enroll-passkey#{link_match.group(1)}")
        await self.page.click("#enroll_passkey_button")
        await self.page.wait_for_url(f"{self.public_base_url}/settings", timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)

    async def add_and_delete_passkey(self) -> None:
        """Adds a passkey and deletes the one the page signed in with, each after a passkey check of the account. The
        page's one authenticator approves the addition with the enrolled passkey, then hands it over (the new passkey's
        options exclude the account's passkeys, so it would refuse to make another): as a second device would, it holds
        only the new passkey, which then approves deleting the enrolled one. That signs the page out. In between, the
        stack's session (the cookie alone, on another passkey of the account) replays the addition's approval: spent, it
        adds nothing, and it deletes nothing either (a check made for another purpose); with no approval at all the
        registration options are refused outright."""
        approval_credentials: list[object] = []

        async def drop_approving_passkey_before_registration(route: Route) -> None:
            approval_credentials.append(self.documents.read_value(route.request.post_data_json, "credential"))
            await self.cdp_session.send("WebAuthn.clearCredentials", {"authenticatorId": self.authenticator_id})
            await route.continue_()

        await self.page.route(
            "**/api/v1/account/passkeys/registration-options", drop_approving_passkey_before_registration, times=1
        )
        await self.page.click("#settings_passkeys_row")
        passkey_rows = self.page.get_by_test_id("settings_passkey_row")
        await expect(passkey_rows).to_have_count(2, timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
        await self.page.click("#settings_add_passkey_button")
        await expect(passkey_rows).to_have_count(3, timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
        await self.check_changes_refused_on_session_alone(approval_credential=approval_credentials[0])
        enrolled_passkey_row = passkey_rows.filter(has=self.page.get_by_test_id("settings_current_passkey_badge"))
        await enrolled_passkey_row.get_by_test_id("settings_delete_passkey_button").click()
        await self.page.get_by_test_id("settings_confirm_delete_passkey_button").click()
        await expect(self.page.locator("#gate_sign_in_button")).to_be_visible(timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
        passkeys_reply = await self.http_client.get(
            f"{self.api.url}/account/passkeys", headers=self.api.account_headers
        )
        self.checks.require(
            passkeys_reply.status_code == 200, message=f"GET /account/passkeys: {passkeys_reply.status_code}"
        )
        remaining_passkeys = passkeys_reply.json()["items"]
        self.checks.require(
            len(remaining_passkeys) == 2, message=f"{len(remaining_passkeys)} passkeys left, expected 2"
        )
        events_reply = await self.http_client.get(f"{self.api.url}/events", headers=self.api.account_headers)
        self.checks.require(events_reply.status_code == 200, message=f"GET /events: {events_reply.status_code}")
        account_event_types = [event["type"] for event in events_reply.json()["items"]]
        for expected_type in ("account.passkey_enrolled_by_link", "account.passkey_added", "account.passkey_deleted"):
            self.checks.require(
                expected_type in account_event_types, message=f"no {expected_type} event: {account_event_types[:10]}"
            )
        # The session alone no longer deletes a passkey: the old route is gone.
        delete_reply = await self.http_client.delete(
            f"{self.api.url}/account/passkeys/{remaining_passkeys[0]['id']}", headers=self.api.account_headers
        )
        self.checks.require(
            delete_reply.status_code == 405,
            message=f"DELETE /account/passkeys/{{id}} answered {delete_reply.status_code}",
        )

    async def check_changes_refused_on_session_alone(self, *, approval_credential: object) -> None:
        """The stack's session cookie, with an addition's approval it did not sign and that was already used: no new
        passkey's options (spent), no deletion (made for another purpose), and none without an approval."""
        replayed_reply = await self.http_client.post(
            f"{self.api.url}/account/passkeys/registration-options",
            json={"credential": approval_credential},
            headers=self.api.account_headers,
        )
        self.checks.require(
            replayed_reply.status_code == 400 and replayed_reply.json().get("code") == "passkey_challenge_expired",
            message=f"replayed approval for new passkey options: {replayed_reply.status_code} {replayed_reply.text[:200]}",
        )
        passkeys_reply = await self.http_client.get(
            f"{self.api.url}/account/passkeys", headers=self.api.account_headers
        )
        session_passkey_id = next(
            passkey["id"] for passkey in passkeys_reply.json()["items"] if passkey["is_current_session"]
        )
        deletion_reply = await self.http_client.post(
            f"{self.api.url}/account/passkeys/{session_passkey_id}/deletion",
            json={"credential": approval_credential},
            headers=self.api.account_headers,
        )
        self.checks.require(
            deletion_reply.status_code == 400,
            message=f"addition approval sent to delete a passkey: {deletion_reply.status_code} {deletion_reply.text[:200]}",
        )
        unapproved_reply = await self.http_client.post(
            f"{self.api.url}/account/passkeys/registration-options", json={}, headers=self.api.account_headers
        )
        # A request body that fails validation is 400 `validation_error` here (app/shared/exception_handlers.py), not 422.
        self.checks.require(
            unapproved_reply.status_code == 400 and unapproved_reply.json().get("code") == "validation_error",
            message=f"new passkey options with no approval: {unapproved_reply.status_code} {unapproved_reply.text[:200]}",
        )
