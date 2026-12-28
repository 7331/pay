"""Fork e2e of the Python SDK (sdk/python/), run by hand when the SDK or the API routes it calls change:

    uv run --project backend --with-editable sdk/python python e2e/python_sdk_flow.py [--scratch-folder DIR] [--keep-stack]

On its own fork stack (e2e/fork_stack.py; ``PAY_E2E_STACK_NAME`` and the port variables keep it apart from others) a
fresh account makes an API token and a webhook on /settings (``ForkStack.sign_up_merchant``), then the SDK
alone, ``PayClient`` and ``AsyncPayClient`` both:

- reads ``/chains`` and ``/rates`` typed (USDC at exactly 1);
- creates a 5 USD USDC invoice with ``order_id``, ``metadata``, ``return_url``, ``success_url`` and ``callback_url``,
  reads it, finds it by ``order_id`` (sync and async), and gets the same invoice back from a repeated create;
- pays it on the fork and waits (async) until it is paid and swept; ``WebhookVerifier`` accepts the real
  ``invoice.paid`` delivery at the webhook and at the callback, and raises on a tampered body and a wrong secret;
- exports the CSV with both clients (the same bytes, the invoice's rows present);
- creates, lists, reads and closes a payment link; creates a deposit address twice (one address), reads it and lists it
  by prefix; creates, pauses, resumes and cancels a schedule that starts tomorrow;
- lists the token's events (sync page, async iteration) with the invoice's ``invoice.paid`` parsed as an ``Invoice``;
- verifies a "Send test event" delivery (``is_test``, an error unless tests are accepted), and gets
  a 404 for an unknown invoice (both clients) and a 401 for a bad token.

The log and results go to the scratch folder; the stack is removed at the end unless ``--keep-stack``.
"""

import secrets
import sys

from async_sdk_client_checks import AsyncSDKClientChecks
from eth_account import Account
from flow_command import FlowCommand, Scenarios
from fork_stack import ForkStack
import httpx
from pay_7331.async_client import AsyncPayClient
from pay_7331.client import PayClient
from pay_7331.models import Invoice
from sdk_webhook_checks import SDKWebhookChecks
from sync_sdk_client_checks import SyncSDKClientChecks
import uvloop

# A well-formed invoice id no account has (``inv_`` and 22 base58 characters).
UNKNOWN_INVOICE_ID = "inv_" + "1" * 22
SDK_TIMEOUT_SECONDS = 60


class PythonSDKScenarios:
    """The one scenario of this flow."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.payer = stack.accounts.create()
        self.api_origin = stack.addresses.api_url.removesuffix("/api/v1")

    def scenarios(self) -> Scenarios:
        return {"scenario_python_sdk": self.scenario_python_sdk}

    async def scenario_python_sdk(self) -> dict[str, object]:
        """The module docstring's steps, with both clients, on a fresh account."""
        payout_address = Account.create().address
        webhook_receiver = self.stack.webhook_receiver
        await webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(payout_address)
            webhook_checks = SDKWebhookChecks(self.stack, merchant=merchant)
            order_id_prefix = f"sdk-{secrets.token_hex(4)}:"
            order_id = f"{order_id_prefix}order-1"
            callback_path = f"/hooks/callback?order={order_id}"
            with PayClient(merchant.api_token, base_url=self.api_origin, timeout=SDK_TIMEOUT_SECONDS) as client:
                client_checks = SyncSDKClientChecks(client, chain_key=self.stack.chain.network.chain_key)
                client_checks.check_chains_and_rates()
                invoice = client_checks.check_order_invoice(
                    order_id,
                    unknown_order_id=f"{order_id_prefix}none",
                    callback_url=f"http://{webhook_receiver.container_name}:8080{callback_path}",
                )
                await self.pay_invoice_on_fork(invoice)
                paid_invoice, async_csv_bytes = await self.run_async_client_steps(
                    merchant.api_token, invoice_id=invoice.id, order_id=order_id, order_id_prefix=order_id_prefix
                )
                self.checks.require(
                    paid_invoice.amount_received == invoice.amount_due,
                    message=f"received {paid_invoice.amount_received}",
                )
                delivery_summary = await webhook_checks.check_paid_deliveries(invoice.id, callback_path=callback_path)
                csv_bytes = client_checks.check_csv_export(invoice.id, async_csv_bytes=async_csv_bytes)
                payment_link_id = client_checks.check_payment_link()
                deposit_address_id = client_checks.check_deposit_address(reference_prefix=order_id_prefix)
                schedule_id = client_checks.check_schedule()
                event_count = client_checks.check_first_event_page(invoice.id)
                sample_invoice_id = await webhook_checks.check_test_delivery()
                for unknown_invoice_id in (UNKNOWN_INVOICE_ID, sample_invoice_id):
                    client_checks.check_unknown_invoice(unknown_invoice_id)
            return {
                "invoice_id": invoice.id,
                "csv_bytes": len(csv_bytes),
                "payment_link_id": payment_link_id,
                "deposit_address_id": deposit_address_id,
                "schedule_id": schedule_id,
                "event_count_first_page": event_count,
                "test_delivery_invoice_id": sample_invoice_id,
                "bad_token_code": self.check_unknown_token(invoice.id),
                **delivery_summary,
            }
        finally:
            await webhook_receiver.stop()

    async def pay_invoice_on_fork(self, invoice: Invoice) -> None:
        chain = self.stack.chain
        self.checks.require(
            invoice.deposit_address is not None and invoice.amount_due is not None,
            message="invoice has no deposit or amount",
        )
        await chain.fund_with_usdc(self.payer.address, base_units=10 * chain.network.usdc_base_units)
        base_units = chain.to_base_units(str(invoice.amount_due), decimals=6)
        transfer_data = chain.build_erc20_transfer_data(str(invoice.deposit_address), base_units=base_units)
        await chain.wait_for_receipt(
            await chain.send_transaction(sender=self.payer.address, to=chain.network.usdc_address, data=transfer_data),
        )

    async def run_async_client_steps(
        self, api_token: str, *, invoice_id: str, order_id: str, order_id_prefix: str
    ) -> tuple[Invoice, bytes]:
        """Waits for the payment, then the async reads: order lookup, prefix iteration, CSV chunks, events, a 404."""
        async with AsyncPayClient(api_token, base_url=self.api_origin, timeout=SDK_TIMEOUT_SECONDS) as async_client:
            client_checks = AsyncSDKClientChecks(async_client)
            paid_invoice = await client_checks.wait_until_paid_and_swept(invoice_id)
            await client_checks.check_order_lookups(invoice_id, order_id=order_id, order_id_prefix=order_id_prefix)
            csv_bytes = await client_checks.export_csv()
            await client_checks.check_paid_event(invoice_id)
            await client_checks.check_unknown_invoice(UNKNOWN_INVOICE_ID)
        return paid_invoice, csv_bytes

    def check_unknown_token(self, invoice_id: str) -> str:
        """A well-formed token no account has reads nothing; the error's code."""
        with PayClient("pay_tok_" + secrets.token_urlsafe(32), base_url=self.api_origin) as unknown_token_client:
            try:
                unknown_token_client.invoices.get(invoice_id)
            except httpx.HTTPStatusError as error:
                error_code = error.response.json()["detail"]
                self.checks.require(
                    error.response.status_code == 401 and error_code == "api_token_invalid",
                    message=f"bad token as {error_code}",
                )
                return error_code
        raise AssertionError("an unknown token read an invoice")


if __name__ == "__main__":
    command = FlowCommand(
        flow_name="python_sdk_flow", description=(__doc__ or "").splitlines()[0], takes_scenario_names=False
    )
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    sys.exit(uvloop.run(stack.run_scenarios(PythonSDKScenarios(stack).scenarios())))
