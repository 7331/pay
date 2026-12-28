"""Fork e2e scenario of ``polygon_fork_flow.py``: Discord messages."""

import asyncio
import secrets

from account_passkey_session import VIRTUAL_AUTHENTICATOR_OPTIONS
from account_settings_page import PASSKEY_STEP_TIMEOUT_MILLISECONDS, AccountSettingsPage
from eth_account import Account
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from operator_passkey_page import OperatorPasskeyPage
from playwright.async_api import Browser, Page, async_playwright, expect
from signed_webhook_deliveries import DISCORD_DELETED_WEBHOOK_ID, SignedWebhookDeliveries

DISCORD_ACTIVE_WEBHOOK_ID = "123456789012345678"
# A forum channel's post: the active webhook's URL names it, and every message must carry it.
DISCORD_ACTIVE_THREAD_ID = "998877665544332211"
DISCORD_OPERATOR_WEBHOOK_ID = "112233445566778899"
# The API's public-write budget, 10 a minute per IP (GCRA), is full again a minute after the last write: the operator's
# passkey steps (enroll a passkey and set the Discord webhook, four writes; add a passkey and delete one, five, with
# three refused replays between) each start on a full budget.
PUBLIC_WRITE_BUDGET_REFILL_SECONDS = 60


class DiscordMessageScenarios:
    """An account's and the operator's messages at the receiver that stands in for discord.com."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.compose = stack.compose
        self.webhook_receiver = stack.webhook_receiver
        self.passkey_session = stack.passkey_session
        self.deliveries = SignedWebhookDeliveries(stack)
        self.payer = stack.accounts.create()

    async def scenario_discord_messages_for_invoice_events(self) -> dict[str, object]:
        """A fresh account sets a Discord webhook on /settings and sends a test message; its paid invoice's "Paid" line
        arrives (429 once, then sent after ``retry_after``) with no mentions parsed, into the thread its URL named; a
        webhook Discord answers a bare 404 for is marked deleted and /settings says so. Then an operator alert reaches the
        operator account's own Discord webhook."""
        payout_address = Account.create().address
        await self.deliveries.start_receiver()
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                try:
                    page = await (await browser.new_context()).new_page()
                    await self.passkey_session.add_virtual_authenticator(page)
                    session_token = await self.passkey_session.sign_up_on_page(
                        page, username=self.stack.create_username(), payout_address=payout_address
                    )
                    account_headers = self.passkey_session.build_request_headers(session_token)
                    await page.goto(f"{self.stack.addresses.public_base_url}/settings")
                    await self.set_discord_webhook_in_settings(
                        page, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID, discord_thread_id=DISCORD_ACTIVE_THREAD_ID
                    )
                    await page.click("#settings_send_test_discord_message_button")
                    await self.webhook_receiver.wait_for_records(
                        description="the Discord test message",
                        condition=lambda records: any(
                            "Test message" in self.read_discord_content(record) and record["answered_status"] == 204
                            for record in self.read_discord_records(
                                records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID
                            )
                        ),
                    )
                    note = "e2e @everyone *discord* <@123>"
                    reply = await self.http_client.post(
                        f"{self.api.url}/invoices",
                        headers=account_headers,
                        json={
                            "price": {"amount": "5", "currency": "USD"},
                            "accepted_assets": {self.network.chain_key: ["USDC"]},
                            "note": note,
                        },
                    )
                    self.checks.require(
                        reply.status_code == 201, message=f"create invoice: {reply.status_code} {reply.text}"
                    )
                    invoice = reply.json()
                    invoice_id = str(invoice["id"])
                    payer = self.payer.address
                    await self.chain.fund_with_usdc(payer, base_units=10 * self.network.usdc_base_units)
                    await self.chain.wait_for_receipt(
                        await self.chain.send_transaction(
                            sender=payer,
                            to=self.network.usdc_address,
                            data=self.chain.build_erc20_transfer_data(
                                str(invoice["deposit_address"]),
                                base_units=self.chain.to_base_units(str(invoice["amount_due"]), decimals=6),
                            ),
                        )
                    )
                    records = await self.webhook_receiver.wait_for_records(
                        description="the Paid message after a 429",
                        condition=lambda records: (
                            [
                                record["answered_status"]
                                for record in self.read_discord_records(
                                    records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID
                                )
                                if "**Paid**" in self.read_discord_content(record)
                            ]
                            == [429, 204]
                        ),
                    )
                    active_records = self.read_discord_records(records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID)
                    paid_record = next(
                        record
                        for record in active_records
                        if "**Paid**" in self.read_discord_content(record) and record["answered_status"] == 204
                    )
                    paid_body = self.webhook_receiver.read_body(paid_record)
                    paid_content = str(paid_body["content"])
                    self.checks.require(
                        paid_body["allowed_mentions"] == {"parse": []},
                        message=f"allowed_mentions {paid_body['allowed_mentions']}",
                    )
                    self.checks.require(
                        paid_content.startswith("**Paid**: 5.00 USD (5.00 USDC)")
                        and f"/i/{invoice_id}" in paid_content,
                        message=f"Paid content: {paid_content}",
                    )
                    self.checks.require(
                        "\\@everyone \\*discord\\* \\<\\@123\\>" in paid_content,
                        message=f"note not escaped: {paid_content}",
                    )
                    self.checks.require(
                        all("0x" not in self.read_discord_content(record) for record in active_records),
                        message="an address in a message",
                    )
                    self.checks.require(
                        all(str(record["user_agent"]).startswith("DiscordBot (") for record in active_records),
                        message="a message without a DiscordBot User-Agent",
                    )
                    self.checks.require(
                        all(
                            f"thread_id={DISCORD_ACTIVE_THREAD_ID}" in str(record["path"]) for record in active_records
                        ),
                        message="a message to the active webhook without its thread id",
                    )
                    await self.set_discord_webhook_in_settings(page, discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID)
                    await page.click("#settings_send_test_discord_message_button")
                    await self.webhook_receiver.wait_for_records(
                        description="the 404 from the deleted Discord webhook",
                        condition=lambda records: any(
                            record["answered_status"] == 404
                            for record in self.read_discord_records(
                                records, discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID
                            )
                        ),
                    )
                    await page.reload()
                    await expect(page.get_by_test_id("settings_discord_row_value")).to_have_text(
                        "Gone in Discord", timeout=SCENARIO_TIMEOUT_SECONDS * 1000
                    )
                    await page.click("#settings_discord_row")
                    await expect(page.locator("#settings_discord_webhook_deleted")).to_be_visible(
                        timeout=SCENARIO_TIMEOUT_SECONDS * 1000
                    )
                    await expect(page.locator("#settings_send_test_discord_message_button")).to_have_count(0)
                    test_reply = await self.http_client.post(
                        f"{self.api.url}/account/discord-webhook/test-messages", headers=account_headers
                    )
                    self.checks.require(
                        test_reply.status_code == 409,
                        message=f"test message to a deleted webhook: {test_reply.status_code}",
                    )
                    deleted_records = self.read_discord_records(
                        await self.webhook_receiver.read_records(), discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID
                    )
                    self.checks.require(
                        len(deleted_records) == 1,
                        message=f"{len(deleted_records)} requests to the deleted webhook, expected 1",
                    )
                    operator_alert_content = await self.check_operator_alert_reaches_discord(browser=browser)
                    return {
                        "invoice_id": invoice_id,
                        "paid_content": paid_content,
                        "operator_alert_content": operator_alert_content,
                        "received": [
                            (self.read_discord_content(record)[:40], record["answered_status"])
                            for record in await self.webhook_receiver.read_records()
                            if record.get("discord")
                        ],
                    }
                finally:
                    await browser.close()
        finally:
            await self.webhook_receiver.stop()

    async def check_operator_alert_reaches_discord(self, *, browser: Browser) -> str:
        """The operator's account (the stack's, its passkey gone with the browser that signed it up) gets a passkey
        through an enrollment link and sets a Discord webhook with it, then adds and deletes a passkey on /settings; a host
        alert recorded by the CLI arrives at the webhook. Answers its content."""
        await asyncio.sleep(PUBLIC_WRITE_BUDGET_REFILL_SECONDS)
        operator_browser_context = await browser.new_context()
        try:
            page = await operator_browser_context.new_page()
            cdp_session = await page.context.new_cdp_session(page)
            await cdp_session.send("WebAuthn.enable")
            authenticator_id = str(
                (
                    await cdp_session.send(
                        "WebAuthn.addVirtualAuthenticator", {"options": VIRTUAL_AUTHENTICATOR_OPTIONS}
                    )
                )["authenticatorId"]
            )
            passkey_page = OperatorPasskeyPage(
                self.stack, page=page, cdp_session=cdp_session, authenticator_id=authenticator_id
            )
            await passkey_page.enroll_by_link()
            await self.set_discord_webhook_in_settings(page, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)
            await AccountSettingsPage(page).close_sheet()
            await asyncio.sleep(PUBLIC_WRITE_BUDGET_REFILL_SECONDS)
            await passkey_page.add_and_delete_passkey()
        finally:
            await operator_browser_context.close()
        exit_code, output = await self.compose.run_operator_cli("record-operator-alert", "--kind", "backup_failed")
        self.checks.require(exit_code == 0, message=f"record-operator-alert exited {exit_code}: {output[-500:]}")
        records = await self.webhook_receiver.wait_for_records(
            description="the operator alert's Discord message",
            condition=lambda records: any(
                "**Needs the operator**" in self.read_discord_content(record) and record["answered_status"] == 204
                for record in self.read_discord_records(records, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)
            ),
        )
        alert_record = next(
            record
            for record in self.read_discord_records(records, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)
            if "**Needs the operator**" in self.read_discord_content(record)
        )
        alert_body = self.webhook_receiver.read_body(alert_record)
        alert_content = str(alert_body["content"])
        self.checks.require(
            alert_body["allowed_mentions"] == {"parse": []},
            message=f"alert allowed_mentions {alert_body['allowed_mentions']}",
        )
        self.checks.require(
            alert_content.startswith("**Needs the operator** (host, backup failed): The hourly Postgres backup"),
            message=f"alert content: {alert_content}",
        )
        self.checks.require(
            alert_body["username"] == "pay-7331", message=f"alert username {alert_body.get('username')}"
        )
        self.checks.require(
            alert_content.endswith(
                f"Reminder every 1 h while it lasts (Settings, Discord) · {self.stack.addresses.public_base_url}/activity"
            ),
            message=f"alert content: {alert_content}",
        )
        self.checks.require(
            "`journalctl -u pay-7331-backup`" in alert_content,
            message=f"alert command not left as code: {alert_content}",
        )
        self.checks.require(
            len(alert_content) <= 2000 and "0x" not in alert_content, message=f"alert content: {alert_content}"
        )
        return alert_content

    async def set_discord_webhook_in_settings(
        self, page: Page, *, discord_webhook_id: str, discord_thread_id: str | None = None
    ) -> None:
        """Sets the Discord webhook in the Discord row's sheet, opening it unless it is open; the sheet stays open."""
        thread_query = f"?thread_id={discord_thread_id}" if discord_thread_id else ""
        if await page.locator("#settings_set_discord_webhook_button").count() == 0:
            await page.click("#settings_discord_row")
        await page.click("#settings_set_discord_webhook_button")
        await page.fill(
            "#settings_discord_webhook_url_input",
            f"https://discord.com/api/webhooks/{discord_webhook_id}/e2e-{secrets.token_urlsafe(48)}{thread_query}",
        )
        await page.click("#settings_confirm_discord_webhook_button")
        await expect(page.locator("#settings_discord_webhook_state")).to_contain_text(
            f"Webhook {discord_webhook_id}" + (f", thread {discord_thread_id}" if discord_thread_id else ""),
            timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS,
        )

    def read_discord_records(
        self, records: list[dict[str, object]], *, discord_webhook_id: str
    ) -> list[dict[str, object]]:
        return [
            record
            for record in records
            if record.get("discord") and f"/webhooks/{discord_webhook_id}/" in str(record["path"])
        ]

    def read_discord_content(self, record: dict[str, object]) -> str:
        return str(self.webhook_receiver.read_body(record)["content"])
