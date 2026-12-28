"""Fork e2e scenarios for the operator key pool and the treasury Safe (2026-10-13; PLAN.md sections 5 and 12), run by
``polygon_fork_flow.py`` after its own:

- Sweeps paid in one block go to different sweeper keys, each sent from its own key.
- The treasury: ``treasury create-safe`` (the watcher sends it from the refund key), ``setup-transactions`` (a
  Transaction Builder batch with its checksum), ``execute-setup`` by the owner, then nothing left to set up; funded,
  the Safe tops a drained refund key back to its target.
- A sweeper with no gas at all: another key sends its top-up with its delegate signature, filling it to its target.
- An allowance cut below what was spent: a drained key pulls nothing, one ``allowance_exhausted`` alert.
- A sweeper key used outside the gateway: frozen, alerted, later sweeps go to other keys; unfrozen by the owner, it
  stays active.
- A retired sweeper: no new sweeps, its USDC and then its POL go back to the Safe.

The treasury scenarios share one Safe (``treasury_safe.py``), so each also runs alone with ``--scenario``.
"""

import asyncio

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak
from flow_command import Scenarios
from fork_stack import ForkStack
from operator_key_records import MAINTENANCE_WAIT_SECONDS, OperatorKeyRecords
from stack_accounts import DEV_ADDRESSES
from treasury_safe import NATIVE_TOKEN_ADDRESS, TreasurySafe

REFUND_KEY_ADDRESS = DEV_ADDRESSES[0]
ALLOWANCE_MODULE_ADDRESS = "0xAA46724893dedD72658219405185Fb0Fc91e091C"
SET_ALLOWANCE_SELECTOR = keccak(text="setAllowance(address,address,uint96,uint16,uint32)")[:4]


class OperatorKeyScenarios:
    """The scenarios of the operator key pool and the treasury Safe, in the order they run."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.records = OperatorKeyRecords(stack)
        self.treasury = TreasurySafe(stack)
        self.payers = [stack.accounts.create() for _ in range(6)]
        # chains.toml local_fork: refund POL low 5, target 15; daily 30.
        self.refund_pol_target_wei = 15 * self.network.native_unit_wei
        # chains.toml local_fork: sweeper POL low 1, target 3.
        self.sweeper_pol_target_wei = 3 * self.network.native_unit_wei
        self.drained_balance_wei = self.network.native_unit_wei // 2

    def scenarios(self) -> Scenarios:
        return {
            "scenario_sweeps_spread_over_the_sweeper_keys": self.scenario_sweeps_spread_over_the_sweeper_keys,
            "scenario_treasury_tops_up_a_drained_refund_key": self.scenario_treasury_tops_up_a_drained_refund_key,
            "scenario_treasury_tops_up_a_sweeper_with_no_gas": self.scenario_treasury_tops_up_a_sweeper_with_no_gas,
            "scenario_treasury_allowance_exhausted_alerts_once": self.scenario_treasury_allowance_exhausted_alerts_once,
            "scenario_sweeper_used_elsewhere_is_frozen": self.scenario_sweeper_used_elsewhere_is_frozen,
            "scenario_retired_sweeper_returns_to_the_treasury": self.scenario_retired_sweeper_returns_to_the_treasury,
        }

    async def scenario_sweeps_spread_over_the_sweeper_keys(self) -> dict[str, object]:
        """Three sweeps recorded together go to three different sweepers, each sent from its own key."""
        invoice_ids = await self.pay_pol_invoices_in_one_block(count=3, note="e2e sweeper pool")
        operator_by_invoice = await self.records.read_sweep_operator_addresses(invoice_ids)
        sweeper_addresses = {account.address for account in self.stack.accounts.sweepers}
        self.checks.require(
            set(operator_by_invoice.values()) <= sweeper_addresses,
            message=f"a sweep went to a key outside the sweeper pool: {operator_by_invoice}",
        )
        self.checks.require(
            len(set(operator_by_invoice.values())) == 3,
            message=f"three sweeps, not three sweepers: {operator_by_invoice}",
        )
        for invoice_id in invoice_ids:
            transaction_hash = await self.stack.database.run_sql(
                "SELECT transaction_hash FROM outgoing_operations WHERE kind = 'sweep' "  # noqa: S608
                f"AND invoice_id = '{invoice_id}' ORDER BY id DESC LIMIT 1",
            )
            sender = await self.read_transaction_sender(transaction_hash)
            self.checks.require(
                sender.lower() == operator_by_invoice[invoice_id].lower(),
                message=f"{invoice_id}: sent by {sender}, recorded for {operator_by_invoice[invoice_id]}",
            )
        return {"operator_by_invoice": operator_by_invoice}

    async def scenario_treasury_tops_up_a_drained_refund_key(self) -> dict[str, object]:
        """The refund key drained below its low mark: one top-up from the treasury Safe brings it back to its target."""
        safe_address = await self.treasury.ensure_ready()
        refund_key_balance = await self.chain.read_native_balance(REFUND_KEY_ADDRESS)
        last_operation_id = await self.records.read_last_operation_id()
        safe_balance_before = await self.chain.read_native_balance(safe_address)
        await self.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(self.drained_balance_wei))
        try:
            top_up_id = await self.records.wait_for_final_top_up(
                REFUND_KEY_ADDRESS, asset_symbol=self.network.native_symbol, after_id=last_operation_id
            )
            topped_up_balance = await self.chain.read_native_balance(REFUND_KEY_ADDRESS)
            moved_wei = int(
                await self.stack.database.run_sql(
                    f"SELECT amount_base_units FROM outgoing_operations WHERE id = {top_up_id}"  # noqa: S608
                )
            )
            safe_balance_after = await self.chain.read_native_balance(safe_address)
            self.checks.require(
                self.refund_pol_target_wei - self.network.native_unit_wei // 10
                <= topped_up_balance
                <= self.refund_pol_target_wei,
                message=f"refund key holds {topped_up_balance} wei after the top-up, target {self.refund_pol_target_wei}",
            )
            self.checks.require(
                safe_balance_before - safe_balance_after == moved_wei, message="the Safe lost other than the top-up"
            )
            top_up_count = await self.records.count_top_ups(
                REFUND_KEY_ADDRESS, asset_symbol=self.network.native_symbol, after_id=last_operation_id
            )
            self.checks.require(
                top_up_count == 1, message=f"{top_up_count} {self.network.native_symbol} top-ups for one drain"
            )
        finally:
            await self.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(refund_key_balance))
        return {
            "safe_address": safe_address,
            "top_up_operation": top_up_id,
            "moved_wei": moved_wei,
            "refund_key_usdc": await self.chain.read_usdc_balance(REFUND_KEY_ADDRESS),
        }

    async def scenario_treasury_tops_up_a_sweeper_with_no_gas(self) -> dict[str, object]:
        """A sweeper at 0 POL cannot pay its own top-up's gas (2026-10-14: every new sweeper starts so): another key
        sends it with the sweeper's delegate signature, and the Safe fills the sweeper to its target with no send by
        hand."""
        safe_address = await self.treasury.ensure_ready()
        sweeper = self.stack.accounts.sweepers[0]
        sweeper_balance = await self.chain.read_native_balance(sweeper.address)
        last_operation_id = await self.records.read_last_operation_id()
        await self.chain.call("anvil_setBalance", sweeper.address, "0x0")
        try:
            top_up_id = await self.records.wait_for_final_top_up(
                sweeper.address, asset_symbol=self.network.native_symbol, after_id=last_operation_id
            )
            sender_and_hash = await self.stack.database.run_sql(
                "SELECT o.operator_address || ' ' || a.transaction_hash FROM outgoing_operations o JOIN outgoing_attempts a "  # noqa: S608
                f"ON a.operation_id = o.id WHERE o.id = {top_up_id} AND a.receipt_succeeded ORDER BY a.id DESC LIMIT 1",
            )
            sender_address, transaction_hash = sender_and_hash.split()
            self.checks.require(
                sender_address != sweeper.address, message=f"the empty sweeper sent its own top-up {top_up_id}"
            )
            self.checks.require(
                (await self.read_transaction_sender(transaction_hash)).lower() == sender_address.lower(),
                message=f"top-up {top_up_id} was not sent by its operation's key {sender_address}",
            )
            sweeper_balance_after = await self.chain.read_native_balance(sweeper.address)
            self.checks.require(
                sweeper_balance_after == self.sweeper_pol_target_wei,
                message=f"sweeper holds {sweeper_balance_after} wei after the top-up, "
                f"target {self.sweeper_pol_target_wei}",
            )
        finally:
            await self.chain.call("anvil_setBalance", sweeper.address, hex(sweeper_balance))
        return {"safe_address": safe_address, "top_up_operation": top_up_id, "sent_by": sender_address}

    async def scenario_treasury_allowance_exhausted_alerts_once(self) -> dict[str, object]:
        """The owner cuts the refund key's POL allowance below what it spent: drained, the key pulls nothing and one
        ``allowance_exhausted`` alert lands; ``execute-setup`` puts the allowance back. Runs on the same stack after
        ``scenario_treasury_tops_up_a_drained_refund_key``, which makes the key spend: without it the cut allowance is
        still unspent and pays out."""
        safe_address = await self.treasury.ensure_ready()
        key_id, _ = await self.records.read_key_state(REFUND_KEY_ADDRESS)
        problem_key = f"allowance_exhausted:{self.network.chain_key}:{key_id}:{self.network.native_symbol}"
        await self.treasury.send_call_as_owner(
            SET_ALLOWANCE_SELECTOR
            + encode(
                ["address", "address", "uint96", "uint16", "uint32"],
                [REFUND_KEY_ADDRESS, NATIVE_TOKEN_ADDRESS, 1, 1440, 0],
            ),
            to=ALLOWANCE_MODULE_ADDRESS,
        )
        refund_key_balance = await self.chain.read_native_balance(REFUND_KEY_ADDRESS)
        last_operation_id = await self.records.read_last_operation_id()
        safe_balance_before = await self.chain.read_native_balance(safe_address)
        await self.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(self.drained_balance_wei))
        try:
            await self.checks.wait_until(
                description="allowance_exhausted alert",
                read=lambda: self.records.count_operator_alerts(problem_key),
                timeout_seconds=MAINTENANCE_WAIT_SECONDS,
            )
            await asyncio.sleep(75)  # another maintenance look: no second alert before the reminder, still no top-up
            alert_count = await self.records.count_operator_alerts(problem_key)
            top_up_count = await self.records.count_top_ups(
                REFUND_KEY_ADDRESS, asset_symbol=self.network.native_symbol, after_id=last_operation_id
            )
            self.checks.require(alert_count == 1, message=f"{alert_count} allowance_exhausted alerts, expected 1")
            self.checks.require(
                top_up_count == 0,
                message=f"{top_up_count} {self.network.native_symbol} top-ups past an exhausted allowance",
            )
            self.checks.require(
                await self.chain.read_native_balance(safe_address) == safe_balance_before,
                message="the Safe paid out past the allowance",
            )
        finally:
            await self.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(refund_key_balance))
        execute_code, execute_output = await self.treasury.execute_setup()
        self.checks.require(execute_code == 0 and "done" in execute_output, message=f"restore: {execute_output[-600:]}")
        return {"problem_key": problem_key, "alerts": alert_count}

    async def scenario_sweeper_used_elsewhere_is_frozen(self) -> dict[str, object]:
        """A sweeper key sends a transaction of its own: frozen with one alert, later sweeps go to other keys, and
        ``operator unfreeze-key`` makes it active again for good."""
        sweeper = self.stack.accounts.sweepers[2]
        await self.checks.wait_until(
            description="the sweeper's nonce row",
            read=lambda: self.stack.database.run_sql(
                f"SELECT next_nonce FROM operator_nonces WHERE operator_address = '{sweeper.address}'"  # noqa: S608
            ),
            timeout_seconds=MAINTENANCE_WAIT_SECONDS,
        )
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(sender=sweeper.address, to=Account.create().address, value_wei=1),
        )

        async def is_sweeper_frozen() -> bool:
            _, status = await self.records.read_key_state(sweeper.address)
            return status == "frozen"

        await self.checks.wait_until(
            is_sweeper_frozen, description="frozen sweeper", timeout_seconds=MAINTENANCE_WAIT_SECONDS
        )
        key_id, _ = await self.records.read_key_state(sweeper.address)
        problem_key = f"operator_key_used_elsewhere:{self.network.chain_key}:{key_id}"
        await self.checks.wait_until(
            description="operator_key_used_elsewhere alert",
            read=lambda: self.records.count_operator_alerts(problem_key),
            timeout_seconds=60,
        )
        list_code, list_output = await self.run_operator_command("list-keys")
        self.checks.require(list_code == 1 and "frozen" in list_output, message=f"list-keys: {list_output[-800:]}")
        invoice_ids = await self.pay_pol_invoices_in_one_block(count=3, note="e2e frozen sweeper")
        operator_by_invoice = await self.records.read_sweep_operator_addresses(invoice_ids)
        self.checks.require(
            sweeper.address not in operator_by_invoice.values(), message=f"a frozen key swept: {operator_by_invoice}"
        )
        unfreeze_code, unfreeze_output = await self.run_operator_command(
            "unfreeze-key", "--address", sweeper.address, "--reason", "e2e: that transaction was the owner's"
        )
        self.checks.require(
            unfreeze_code == 0 and "active again" in unfreeze_output, message=f"unfreeze-key: {unfreeze_output[-600:]}"
        )
        await asyncio.sleep(
            75
        )  # a maintenance look past the unfreeze: the skipped nonce is not used elsewhere any more
        _, status = await self.records.read_key_state(sweeper.address)
        self.checks.require(status == "active", message="the unfrozen key was frozen again")
        return {
            "frozen_key": key_id,
            "sweeps_meanwhile": operator_by_invoice,
            "alerts": await self.records.count_operator_alerts(problem_key),
        }

    async def scenario_retired_sweeper_returns_to_the_treasury(self) -> dict[str, object]:
        """``operator retire-key``: no more sweeps for the key; its USDC and then its POL go back to the treasury Safe;
        ``setup-transactions`` then removes it as a delegate."""
        safe_address = await self.treasury.ensure_ready()
        native_symbol, usdc_base_units = self.network.native_symbol, self.network.usdc_base_units
        retired = self.stack.accounts.sweepers[1]
        await self.chain.fund_with_usdc(retired.address, base_units=5 * usdc_base_units)
        baseline_operation_id = await self.records.read_last_operation_id()
        safe_usdc_before = await self.chain.read_usdc_balance(safe_address)
        safe_pol_before = await self.chain.read_native_balance(safe_address)
        retire_code, retire_output = await self.run_operator_command("retire-key", "--address", retired.address)
        self.checks.require(
            retire_code == 0 and "retired" in retire_output, message=f"retire-key: {retire_output[-600:]}"
        )
        invoice_ids = await self.pay_pol_invoices_in_one_block(count=2, note="e2e retired sweeper")
        operator_by_invoice = await self.records.read_sweep_operator_addresses(invoice_ids)
        self.checks.require(
            retired.address not in operator_by_invoice.values(), message=f"a retired key swept: {operator_by_invoice}"
        )
        usdc_returned = await self.records.wait_for_final_treasury_return(retired.address, asset_symbol="USDC")
        pol_returned = await self.records.wait_for_final_treasury_return(retired.address, asset_symbol=native_symbol)
        self.checks.require(
            await self.chain.read_usdc_balance(retired.address) == 0, message="the retired key kept USDC"
        )
        self.checks.require(
            usdc_returned == 5 * usdc_base_units, message=f"{usdc_returned} USDC base units returned, expected 5 USDC"
        )

        # The same Safe can refill another key during the return. Compare its net balance with both movements.
        usdc_gained = await self.chain.read_usdc_balance(safe_address) - safe_usdc_before
        self.checks.require(
            usdc_gained + await self.records.sum_final_top_ups("USDC", after_id=baseline_operation_id) == usdc_returned,
            message="the Safe did not get the USDC",
        )
        pol_gained = await self.chain.read_native_balance(safe_address) - safe_pol_before
        self.checks.require(
            pol_gained + await self.records.sum_final_top_ups(native_symbol, after_id=baseline_operation_id)
            == pol_returned,
            message=f"the Safe did not get the {native_symbol}",
        )
        self.checks.require(
            await self.chain.read_native_balance(retired.address) < self.network.native_unit_wei // 5,
            message="the retired key kept more than its gas reserve",
        )
        setup_code, setup_output = await self.treasury.run_treasury_command("setup-transactions")
        self.checks.require(
            setup_code == 0 and f"removeDelegate({retired.address}" in setup_output,
            message=f"setup-transactions after retiring: {setup_output[-600:]}",
        )
        return {
            "usdc_returned": usdc_returned,
            "pol_returned_wei": pol_returned,
            "sweeps_meanwhile": operator_by_invoice,
        }

    async def pay_pol_invoices_in_one_block(self, *, count: int, note: str) -> list[str]:
        """``count`` 2 POL invoices to fresh destinations, paid in one block by different payers; their ids, swept."""
        native_symbol = self.network.native_symbol
        invoices = [
            await self.stack.api.create_invoice(
                amount="2",
                currency=native_symbol,
                asset_symbols=[native_symbol],
                destination_address=Account.create().address,
                note=f"{note} {index}",
            )
            for index in range(count)
        ]
        await self.chain.pause_mining()
        try:
            transaction_hashes = [
                await self.chain.send_transaction(
                    sender=payer.address,
                    to=str(invoice["deposit_address"]),
                    value_wei=2 * self.network.native_unit_wei,
                )
                for invoice, payer in zip(invoices, self.payers, strict=False)
            ]
            await self.chain.call("evm_mine")
        finally:
            await self.chain.resume_mining()
        for transaction_hash in transaction_hashes:
            await self.chain.wait_for_receipt(transaction_hash)
        invoice_ids = [str(invoice["id"]) for invoice in invoices]
        for invoice_id in invoice_ids:
            await self.stack.api.wait_for_invoice(
                invoice_id, description="final sweep", condition=self.stack.api.is_last_sweep_final
            )
        return invoice_ids

    async def read_transaction_sender(self, transaction_hash: str) -> str:
        match await self.chain.call("eth_getTransactionByHash", transaction_hash):
            case dict() as transaction:
                return str(transaction["from"])
        raise AssertionError(f"no transaction {transaction_hash}")

    async def run_operator_command(self, command: str, *options: str) -> tuple[int, str]:
        return await self.stack.compose.run_operator_cli(
            "operator", command, "--chain", self.network.chain_key, *options
        )
