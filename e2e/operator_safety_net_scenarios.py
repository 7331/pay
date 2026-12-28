"""Fork e2e scenarios of ``polygon_fork_flow.py``: what warns the operator, and what gets money out by hand."""

import asyncio
from decimal import Decimal
import hmac
import re
import time

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak
from fork_chains import ALWAYS_REVERTING_CODE, DEV_ADDRESSES
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from json_documents import JSONDocuments


class OperatorSafetyNetScenarios:
    """``reconcile``, the operator alerts and the watcher's health; a sweep with no gas, one a frozen token holds up,
    and a deposit whose invoice is lost."""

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
        self.watcher = stack.watcher
        self.documents = JSONDocuments()
        self.reverting_sweep_payer = stack.accounts.create()
        self.out_of_gas_payer = stack.accounts.create()
        self.lost_invoice_payer = stack.accounts.create()
        self.third_party = stack.accounts.create()
        self.frozen_token_payer = stack.accounts.create()
        self.lapsed_payer = stack.accounts.create()

    async def scenario_reconcile_names_and_alerts_a_failed_sweep(self) -> dict[str, object]:
        """The operator's safety net: `reconcile` exits 0 on a clean stack, exits 1 naming a paid invoice
        whose sweep reverted (one `operator.alert`, not repeated on the next check), and is clean again once that is
        swept by hand. Runs first: later scenarios leave work behind."""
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
            await self.chain.pay_native(
                str(invoice["deposit_address"]),
                sender=self.reverting_sweep_payer.address,
                value_wei=2 * self.network.native_unit_wei,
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
            # The watcher checks every `operator_check_interval_seconds`.
            deadline = time.monotonic() + 100
            while await self.database.count_operator_alerts(kind="sweep_failed", invoice_id=invoice_id) == 0:
                self.checks.require(
                    time.monotonic() < deadline, message=f"no operator.alert sweep_failed for {invoice_id}"
                )
                await asyncio.sleep(2)
            # Past the next check: a problem still open is not alerted again before its reminder.
            await asyncio.sleep(2 * self.network.operator_check_interval_seconds)
            alert_count = await self.database.count_operator_alerts(kind="sweep_failed", invoice_id=invoice_id)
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
        return {
            "invoice_id": invoice_id,
            "sweeps": invoice["sweeps"],
            "alert_count": alert_count,
            "flagged_reconcile": flagged_output[-2500:],
        }

    async def scenario_frozen_watcher_turns_unhealthy(self) -> dict[str, object]:
        """A frozen watcher's container turns unhealthy, then healthy once it ticks again."""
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
            "seconds_to_unhealthy": seconds_to_unhealthy,
            "seconds_to_healthy": seconds_to_healthy,
        }

    async def scenario_operator_out_of_gas_sweep_waits(self) -> dict[str, object]:
        """The operator cannot pay a sweep's gas: the sweep waits (no failure, no ``is_sweep_blocked``) and goes out
        once the operator has gas again."""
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
            await self.chain.pay_native(
                str(invoice["deposit_address"]), sender=payer.address, value_wei=2 * self.network.native_unit_wei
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
        """Postgres gone, the host alive: `recover-deposit --from-log -`, fed the API's `invoice_create`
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
            await self.chain.pay_usdc(deposit_address, sender=payer, base_units=amount_base_units)
            await self.chain.pay_native(deposit_address, sender=payer, value_wei=native_payment_wei)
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

    async def call_usdc_blacklister(self, function_signature: str, *, address: str) -> None:
        """``blacklist`` or ``unBlacklist`` an address on Polygon's USDC, as its blacklister (impersonated on the fork):
        Circle's FiatToken ``transfer`` is ``notBlacklisted(msg.sender)`` and ``notBlacklisted(to)``
        (https://github.com/circlefin/stablecoin-evm, ``contracts/v1/FiatTokenV1.sol``, ``Blacklistable.sol``)."""
        blacklister_reply = await self.chain.call(
            "eth_call",
            {"to": self.network.usdc_address, "data": "0x" + keccak(text="blacklister()")[:4].hex()},
            "latest",
        )
        blacklister_address = "0x" + str(blacklister_reply)[-40:]
        await self.chain.call("anvil_impersonateAccount", blacklister_address)
        await self.chain.call("anvil_setBalance", blacklister_address, hex(self.network.native_unit_wei))
        call_data = "0x" + (keccak(text=function_signature)[:4] + encode(["address"], [address])).hex()
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(sender=blacklister_address, to=self.network.usdc_address, data=call_data),
        )

    def count_sweeps(self, invoice: dict[str, object], *, status: str, asset_symbol: str | None = None) -> int:
        match invoice["sweeps"]:
            case list() as sweeps:
                return sum(
                    1
                    for sweep in sweeps
                    if sweep["status"] == status and (asset_symbol is None or sweep["asset_symbol"] == asset_symbol)
                )
            case sweeps:
                raise AssertionError(f"sweeps is {sweeps!r}")

    async def scenario_frozen_token_skipped_by_hand(self) -> dict[str, object]:
        """A frozen token holds up a whole deposit: USDC blacklists the destination, so the sweep of a USDC invoice that
        also got 1 POL reverts and the invoice is ``is_sweep_blocked``. ``sweep-invoice --skip-token POL`` and
        ``--skip-token NOPE`` are errors; ``--skip-token USDC`` moves the POL and leaves the USDC, and the next sweep
        that lists USDC fails again, so the invoice is blocked again. Unblacklisted, a plain ``sweep-invoice`` moves the
        USDC and clears it."""
        destination = Account.create().address
        payer = self.frozen_token_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=destination,
            note="e2e frozen token skipped by hand",
        )
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        await self.call_usdc_blacklister("blacklist(address)", address=destination)
        try:
            await self.chain.fund_with_usdc(payer, base_units=10 * self.network.usdc_base_units)
            # One block for both, so no sweep moves the POL before the USDC is there to revert it.
            await self.chain.pause_mining()
            try:
                payment_hashes = [
                    await self.chain.send_transaction(
                        sender=payer, to=deposit_address, value_wei=self.network.native_unit_wei
                    ),
                    await self.chain.send_transaction(
                        sender=payer,
                        to=self.network.usdc_address,
                        data=self.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units),
                    ),
                ]
            finally:
                await self.chain.resume_mining()
            for payment_hash in payment_hashes:
                await self.chain.wait_for_receipt(payment_hash)
            await self.api.wait_for_invoice(
                invoice_id,
                description="paid with its sweep blocked by the frozen destination",
                condition=lambda current: current["status"] == "paid" and bool(current["is_sweep_blocked"]),
            )
            native_exit_code, native_output = await self.compose.run_operator_cli(
                "sweep-invoice", invoice_id, "--skip-token", self.network.native_symbol
            )
            self.checks.require(
                native_exit_code == 1 and "native coin" in native_output,
                message=f"--skip-token {self.network.native_symbol}: {native_output[-500:]}",
            )
            unknown_exit_code, unknown_output = await self.compose.run_operator_cli(
                "sweep-invoice", invoice_id, "--skip-token", "NOPE"
            )
            self.checks.require(
                unknown_exit_code == 1 and "asset_not_supported" in unknown_output,
                message=f"--skip-token NOPE: {unknown_output[-500:]}",
            )
            exit_code, skip_output = await self.compose.run_operator_cli(
                "sweep-invoice", invoice_id, "--skip-token", "usdc"
            )
            self.checks.require(
                exit_code == 0, message=f"sweep-invoice --skip-token usdc exited {exit_code}: {skip_output[-500:]}"
            )
            deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
            while await self.chain.read_native_balance(destination) != self.network.native_unit_wei:
                self.checks.require(
                    time.monotonic() < deadline,
                    message=f"{invoice_id}: the {self.network.native_symbol} never reached the destination",
                )
                await asyncio.sleep(2)
            self.checks.require(
                await self.chain.read_usdc_balance(deposit_address) == amount_base_units,
                message=f"{invoice_id}: the skipped USDC left the deposit",
            )
            # The API lists final sweeps per asset first, then those under way, then the failed ones.
            reblocked_invoice = await self.api.wait_for_invoice(
                invoice_id,
                description="blocked again by the next sweep that lists USDC",
                condition=lambda current: (
                    bool(current["is_sweep_blocked"])
                    and self.count_sweeps(current, status="final", asset_symbol=self.network.native_symbol) == 1
                    and self.count_sweeps(current, status="failed") == 2
                ),
            )
        finally:
            await self.call_usdc_blacklister("unBlacklist(address)", address=destination)
        exit_code, sweep_output = await self.compose.run_operator_cli("sweep-invoice", invoice_id)
        self.checks.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="the USDC swept by hand, is_sweep_blocked cleared",
            condition=lambda current: (
                not current["is_sweep_blocked"] and self.count_sweeps(current, status="final", asset_symbol="USDC") == 1
            ),
        )
        destination_usdc_base_units = await self.chain.read_usdc_balance(destination)
        self.checks.require(
            destination_usdc_base_units == amount_base_units,
            message=f"destination holds {destination_usdc_base_units} USDC base units, expected {amount_base_units}",
        )
        # The USDC the skipped sweeps left was the invoice's own payment, never a late one.
        self.checks.require(
            not invoice["has_late_payment"], message=f"{invoice_id}: the skipped USDC was flagged as a late payment"
        )
        return {"invoice_id": invoice_id, "sweeps_while_frozen": reblocked_invoice["sweeps"], "sweeps": invoice["sweeps"],
                "destination_usdc_base_units": destination_usdc_base_units}  # fmt: skip

    async def scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late(self) -> dict[str, object]:
        """A false late payment: a USDC invoice underpaid (and sent 1 POL besides) lapses, so it closes and
        its closing sweep reverts on the frozen destination (``is_sweep_blocked``). ``sweep-invoice --skip-token usdc``
        moves the POL; the credited USDC stays in the closed deposit, and the rescan asks for its sweep again (blocked
        again) without calling it a late payment."""
        destination = Account.create().address
        payer = self.lapsed_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=destination,
            note="e2e frozen token on a lapsed underpaid invoice",
            lifetime_seconds=300,
        )
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        underpaid_base_units = self.network.usdc_base_units
        await self.call_usdc_blacklister("blacklist(address)", address=destination)
        try:
            await self.chain.fund_with_usdc(payer, base_units=5 * self.network.usdc_base_units)
            await self.chain.pause_mining()
            try:
                payment_hashes = [
                    await self.chain.send_transaction(
                        sender=payer, to=deposit_address, value_wei=self.network.native_unit_wei
                    ),
                    await self.chain.send_transaction(
                        sender=payer,
                        to=self.network.usdc_address,
                        data=self.chain.build_erc20_transfer_data(deposit_address, base_units=underpaid_base_units),
                    ),
                ]
            finally:
                await self.chain.resume_mining()
            for payment_hash in payment_hashes:
                await self.chain.wait_for_receipt(payment_hash)
            await self.api.wait_for_invoice(
                invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
            )
            # An underpaid invoice closes at underpaid_open_until; move it (and the payment window) instead of waiting.
            # A day back, since the finalized block's own time decides and the fork's clock runs behind.
            await self.database.run_sql(
                "update invoices set expires_at = now() - interval '1 day', "
                f"underpaid_open_until = now() - interval '1 day' where id = '{invoice_id}'",
            )
            await self.api.wait_for_invoice(
                invoice_id,
                description="lapsed, its closing sweep blocked by the frozen destination",
                condition=lambda current: (
                    bool(current["is_sweep_blocked"]) and self.count_sweeps(current, status="failed") >= 1
                ),
            )
            exit_code, skip_output = await self.compose.run_operator_cli(
                "sweep-invoice", invoice_id, "--skip-token", "usdc"
            )
            self.checks.require(
                exit_code == 0, message=f"sweep-invoice --skip-token usdc exited {exit_code}: {skip_output[-500:]}"
            )
            failed_before_rescan = self.count_sweeps(
                await self.api.wait_for_invoice(
                    invoice_id,
                    description=f"the {self.network.native_symbol} swept past the skipped USDC",
                    condition=lambda current: (
                        self.count_sweeps(current, status="final", asset_symbol=self.network.native_symbol) == 1
                    ),
                ),
                status="failed",
            )
            # The rescan finds the USDC on the closed invoice and asks for its sweep, which the frozen token fails again.
            rescanned_invoice = await self.api.wait_for_invoice(
                invoice_id,
                description="the rescan's sweep of the left USDC, blocked again",
                condition=lambda current: (
                    bool(current["is_sweep_blocked"])
                    and self.count_sweeps(current, status="failed") > failed_before_rescan
                ),
            )
            self.checks.require(
                await self.chain.read_usdc_balance(deposit_address) == underpaid_base_units,
                message=f"{invoice_id}: the skipped USDC left the deposit",
            )
            self.checks.require(
                not rescanned_invoice["has_late_payment"],
                message=f"{invoice_id}: the credited USDC the skipped sweeps left was flagged as a late payment",
            )
        finally:
            await self.call_usdc_blacklister("unBlacklist(address)", address=destination)
        exit_code, sweep_output = await self.compose.run_operator_cli("sweep-invoice", invoice_id)
        self.checks.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="the USDC swept by hand, still not late",
            condition=lambda current: (
                not current["is_sweep_blocked"] and self.count_sweeps(current, status="final", asset_symbol="USDC") == 1
            ),
        )
        self.checks.require(
            not invoice["has_late_payment"], message=f"{invoice_id}: flagged late once the USDC was swept"
        )
        return {"invoice_id": invoice_id, "status": invoice["status"], "sweeps": invoice["sweeps"]}
