"""Fork e2e scenarios of ``polygon_fork_flow.py``: what warns the operator, and what gets money out by hand."""

import asyncio
from decimal import Decimal
import hmac
import re
import time

from eth_account import Account
from fork_stack import ForkStack
from json_documents import JSONDocuments
from settlement_records import SettlementRecords
from stack_accounts import DEV_ADDRESSES
from watcher_container import WatcherContainer

# PUSH1 0 PUSH1 0 REVERT: every call to the destination with this code reverts.
ALWAYS_REVERTING_CODE = "0x60006000fd"


class OperatorSafetyNetScenarios:
    """``reconcile``, the operator alerts and the watcher's health; a sweep with no gas; a deposit whose invoice is lost."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.database = stack.database
        self.compose = stack.compose
        self.runner = stack.runner
        self.environment = stack.environment
        self.watcher = WatcherContainer(stack)
        self.records = SettlementRecords(stack)
        self.documents = JSONDocuments()
        self.reverting_sweep_payer = stack.accounts.create()
        self.out_of_gas_payer = stack.accounts.create()
        self.lost_invoice_payer = stack.accounts.create()
        self.third_party = stack.accounts.create()

    async def scenario_reconcile_alerts_and_watcher_health(self) -> dict[str, object]:
        """The operator's safety net (2026-10-12): `reconcile` exits 0 on a clean stack, exits 1 naming a paid invoice
        whose sweep reverted (one `operator.alert`, not repeated on the next check), and is clean again once that is
        swept by hand. A frozen watcher's container turns unhealthy, then healthy once it ticks again. Runs first: later
        scenarios leave work behind."""
        exit_code, clean_output = await self.compose.run_operator_cli("reconcile", "--chain", self.network.chain_key)
        self.checks.require(
            exit_code == 0, message=f"reconcile on a clean stack exited {exit_code}: {clean_output[-1500:]}"
        )
        destination = Account.create().address
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e reconcile: a sweep that reverts",
        )
        invoice_id = str(invoice["id"])
        await self.chain.call("anvil_setCode", destination, ALWAYS_REVERTING_CODE)
        try:
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=self.reverting_sweep_payer.address,
                    to=str(invoice["deposit_address"]),
                    value_wei=2 * self.network.native_unit_wei,
                ),
            )
            invoice = await self.api.wait_for_invoice(
                invoice_id,
                description="paid with its sweep blocked",
                condition=lambda current: current["status"] == "paid" and bool(current["is_sweep_blocked"]),
            )
            await self.database.wait_for_account_events(
                invoice_id, expected_types={"invoice.paid", "invoice.sweep_failed"}
            )
            exit_code, flagged_output = await self.compose.run_operator_cli(
                "reconcile", "--chain", self.network.chain_key
            )
            self.checks.require(exit_code == 1, message=f"reconcile with an unswept paid deposit exited {exit_code}")
            self.checks.require(
                "== deposit_balances: 1 need attention" in flagged_output
                and f"sweep-invoice {invoice_id}" in flagged_output,
                message=f"reconcile did not name {invoice_id}: {flagged_output[-2000:]}",
            )
            # The watcher checks once a minute.
            deadline = time.monotonic() + 100
            while await self.records.count_operator_alerts(alert_kind="sweep_failed", invoice_id=invoice_id) == 0:
                self.checks.require(
                    time.monotonic() < deadline, message=f"no operator.alert sweep_failed for {invoice_id}"
                )
                await asyncio.sleep(2)
            # Past the next check: a problem still open is not alerted again before its reminder.
            await asyncio.sleep(70)
            alert_count = await self.records.count_operator_alerts(alert_kind="sweep_failed", invoice_id=invoice_id)
            self.checks.require(
                alert_count == 1, message=f"{alert_count} sweep_failed alerts for {invoice_id}, expected 1"
            )
        finally:
            await self.chain.call("anvil_setCode", destination, "0x")
        exit_code, sweep_output = await self.compose.run_operator_cli("sweep-invoice", invoice_id)
        self.checks.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
        # The failed sweep stays listed (the API lists it after the final one), so look for any final sweep.
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="final sweep by hand, is_sweep_blocked cleared",
            condition=lambda current: (
                not current["is_sweep_blocked"]
                and any(sweep["status"] == "final" for sweep in self.documents.read_objects(current, "sweeps"))
            ),
        )
        exit_code, cleaned_output = await self.compose.run_operator_cli("reconcile", "--chain", self.network.chain_key)
        self.checks.require(
            exit_code == 0, message=f"reconcile after the sweep by hand exited {exit_code}: {cleaned_output[-1500:]}"
        )
        container_id = (await self.compose.run("ps", "-q", "watcher")).strip()
        self.checks.require(
            await self.watcher.read_health(container_id) == "healthy",
            message="the watcher was not healthy before the freeze",
        )
        await self.runner.run(["docker", "kill", "--signal", "STOP", container_id])
        try:
            seconds_to_unhealthy = await self.watcher.wait_for_health(
                container_id, status="unhealthy", timeout_seconds=180
            )
        finally:
            await self.runner.run(["docker", "kill", "--signal", "CONT", container_id])
        seconds_to_healthy = await self.watcher.wait_for_health(container_id, status="healthy", timeout_seconds=60)
        return {
            "invoice_id": invoice_id,
            "sweeps": invoice["sweeps"],
            "alert_count": alert_count,
            "flagged_reconcile": flagged_output[-2500:],
            "seconds_to_unhealthy": seconds_to_unhealthy,
            "seconds_to_healthy": seconds_to_healthy,
        }

    async def scenario_operator_out_of_gas_sweep_waits(self) -> dict[str, object]:
        """The operator cannot pay a sweep's gas: the sweep waits (no failure, no ``is_sweep_blocked``) and goes out once the
        operator has gas again."""
        payer = self.out_of_gas_payer
        # Every key a sweep may go to: the sweepers, and the refund key they fall back to.
        operator_balances = {
            address: await self.chain.read_native_balance(address)
            for address in [DEV_ADDRESSES[0], *(account.address for account in self.stack.accounts.sweepers)]
        }
        for address in operator_balances:
            await self.chain.call("anvil_setBalance", address, hex(10**12))
        try:
            invoice = await self.api.create_invoice(
                amount="2",
                currency=self.network.native_symbol,
                asset_symbols=[self.network.native_symbol],
                destination_address=Account.create().address,
                note="e2e operator out of gas",
            )
            invoice_id = str(invoice["id"])
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=payer.address, to=str(invoice["deposit_address"]), value_wei=2 * self.network.native_unit_wei
                ),
            )
            invoice = await self.api.wait_for_invoice(
                invoice_id, description="paid", condition=lambda current: current["status"] == "paid"
            )
            await asyncio.sleep(20)  # ten ticks without gas
            invoice = await self.api.read_invoice(invoice_id)
            self.checks.require(not invoice["is_sweep_blocked"], message="a sweep without gas blocked the invoice")
            # Nothing is signed: a nonce taken now would block the key, its own top-up included, until this sweep mines.
            self.checks.require(
                all(
                    sweep["status"] == "pending" and sweep["transaction_hash"] is None
                    for sweep in self.documents.read_objects(invoice, "sweeps")
                ),
                message=f"sweeps without gas: {invoice['sweeps']}",
            )
        finally:
            for address, balance in operator_balances.items():
                await self.chain.call("anvil_setBalance", address, hex(balance))
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        return {"invoice_id": invoice_id, "sweeps": invoice["sweeps"]}

    async def delete_invoice_rows(self, invoice_id: str) -> None:
        """The invoice and every row naming it, as if Postgres had lost them: no row keeps its salt."""
        self.checks.require(
            re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id) is not None, message=f"not an invoice id: {invoice_id!r}"
        )
        await self.database.run_sql(
            "DO $$ DECLARE table_name_with_invoice text; BEGIN "
            "FOR table_name_with_invoice IN SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'invoice_id' LOOP "
            f"EXECUTE format('DELETE FROM %I WHERE invoice_id = %L', table_name_with_invoice, '{invoice_id}'); END LOOP; "
            f"DELETE FROM invoices WHERE id = '{invoice_id}'; END $$",
        )

    def read_recovered_field(self, output: str, *, field: str) -> str:
        """A ``\t<field>\t<value>`` line of ``recover-deposit``; for ``balance``, ``field`` is ``balance\t<symbol>``."""
        for line in output.splitlines():
            if line.startswith(f"\t{field}\t"):
                return line.removeprefix(f"\t{field}\t")
        raise AssertionError(f"recover-deposit printed no {field!r} line: {output[-800:]}")

    async def scenario_deposit_recovered_after_its_invoice_row_is_lost(self) -> dict[str, object]:
        """Postgres gone, the host alive (2026-10-12): `recover-deposit --from-log -`, fed the API's `invoice_create`
        line and an unreachable database, finds the same address and its balances, and its printed sweep call, sent by a
        third party, moves both coins to the destination. The stored salt is the HMAC of the id under the stack's
        `PAY_INVOICE_SALT_SEED`, and the log line never holds either."""
        destination = Account.create().address
        payer = self.lost_invoice_payer.address
        third_party = self.third_party.address
        native_payment_wei = self.network.native_unit_wei
        # Stopped first, so nothing sweeps or records the deposit before its row is lost.
        await self.watcher.stop()
        try:
            invoice = await self.api.create_invoice(
                amount="5",
                currency="USD",
                asset_symbols=["USDC"],
                destination_address=destination,
                note="e2e deposit recovered without its row",
            )
            invoice_id = str(invoice["id"])
            deposit_address = str(invoice["deposit_address"])
            amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
            stored_salt_hex = await self.database.run_sql(
                f"SELECT encode(invoice_salt, 'hex') FROM invoices WHERE id = '{invoice_id}'"
            )
            invoice_salt_seed = self.environment.read_setting("PAY_INVOICE_SALT_SEED")
            derived_salt_hex = hmac.digest(bytes.fromhex(invoice_salt_seed), invoice_id.encode("ascii"), "sha256").hex()
            self.checks.require(
                stored_salt_hex == derived_salt_hex, message="the stored salt is not HMAC-SHA256(seed, invoice id)"
            )
            await self.chain.fund_with_usdc(payer, base_units=amount_base_units)
            transfer_data = self.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units)
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(sender=payer, to=self.network.usdc_address, data=transfer_data),
            )
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(sender=payer, to=deposit_address, value_wei=native_payment_wei),
            )
            await self.delete_invoice_rows(invoice_id)
            remaining_rows = await self.database.run_sql(
                f"SELECT count(*) FROM invoices WHERE id = '{invoice_id}' OR deposit_address = '{deposit_address}'",  # noqa: S608
            )
            self.checks.require(remaining_rows == "0", message=f"{remaining_rows} invoice rows left after the wipe")
            api_log = await self.compose.run("logs", "--no-color", "--no-log-prefix", "api")
            self.checks.require(
                invoice_salt_seed not in api_log and derived_salt_hex not in api_log,
                message="the API log holds a seed or salt",
            )
            captured_lines = [line for line in api_log.splitlines() if invoice_id in line and "invoice_create" in line]
            self.checks.require(
                len(captured_lines) == 1, message=f"{len(captured_lines)} invoice_create lines for {invoice_id}"
            )
            captured_record = self.documents.object_reader.validate_json(captured_lines[0])
            self.checks.require(
                captured_record.get("deposit_address") == deposit_address
                and captured_record.get("destination_address") == destination,
                message=f"the invoice_create line names {captured_record}",
            )
            (self.stack.scratch_folder / "recovery_invoice_create.jsonl").write_text(captured_lines[0] + "\n")
            # An unreachable database: recovery must not need one.
            exit_code, output = await self.compose.run_operator_cli(
                "recover-deposit",
                "--from-log",
                "-",
                input_text=captured_lines[0] + "\n",
                run_options=["-e", "DATABASE_URL=postgresql+psycopg://nobody:nothing@database-is-gone:5432/pay"],
            )
            self.checks.require(exit_code == 0, message=f"recover-deposit exited {exit_code}: {output[-800:]}")
            self.checks.require(
                f"deposit {deposit_address}" in output,
                message=f"recover-deposit predicted another address: {output[-800:]}",
            )
            recovered_usdc = Decimal(self.read_recovered_field(output, field="balance\tUSDC"))
            recovered_pol = Decimal(self.read_recovered_field(output, field="balance\tPOL"))
            self.checks.require(
                recovered_usdc == Decimal(amount_base_units).scaleb(-6) and recovered_pol == Decimal(1),
                message=f"recover-deposit shows {recovered_usdc} USDC and {recovered_pol} {self.network.native_symbol}",
            )
            sweep_target = self.read_recovered_field(output, field="sweep to")
            sweep_data = self.read_recovered_field(output, field="sweep data")
            self.checks.require(
                sweep_target == self.stack.factory_addresses[self.network.chain_key],
                message=f"sweep goes to {sweep_target}, not the factory",
            )
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(sender=third_party, to=sweep_target, data=sweep_data, gas=600_000),
            )
            destination_usdc = await self.chain.read_usdc_balance(destination)
            destination_wei = await self.chain.read_native_balance(destination)
            self.checks.require(
                destination_usdc == amount_base_units, message=f"destination holds {destination_usdc} USDC base units"
            )
            self.checks.require(
                destination_wei == native_payment_wei, message=f"destination holds {destination_wei} wei"
            )
            self.checks.require(
                await self.chain.read_usdc_balance(deposit_address) == 0
                and await self.chain.read_native_balance(deposit_address) == 0,
                message="money left in the deposit after the sweep",
            )
            # By hand, after the sweep: the same address, nothing left.
            exit_code, typed_output = await self.compose.run_operator_cli(
                "recover-deposit",
                "--invoice-id",
                invoice_id,
                "--destination",
                destination,
                "--chain",
                self.network.chain_key,
            )
            self.checks.require(
                exit_code == 0 and f"deposit {deposit_address}" in typed_output and "nothing to sweep" in typed_output,
                message=f"recover-deposit by hand after the sweep: {exit_code} {typed_output[-800:]}",
            )
        finally:
            await self.watcher.start()
        return {
            "invoice_id": invoice_id,
            "deposit_address": deposit_address,
            "recovered_usdc": str(recovered_usdc),
            "recovered_pol": str(recovered_pol),
            "destination_usdc_base_units": destination_usdc,
            "destination_wei": destination_wei,
        }
