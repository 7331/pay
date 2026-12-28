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

The treasury scenarios share one Safe (``ensure_treasury``), so each also runs alone with ``--scenario``.
"""

import asyncio
from functools import partial
import json
import re

from eth_abi import encode
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak
from flow_checks import FlowChecks
from flow_command import Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from stack_accounts import DEV_ADDRESSES

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
CHECKS = FlowChecks()
FORK_CHAIN_KEY = NETWORK.chain_key
NATIVE_SYMBOL = NETWORK.native_symbol
NATIVE_UNIT_WEI = NETWORK.native_unit_wei
USDC_BASE_UNITS = NETWORK.usdc_base_units
PRIMARY_CHAIN = NETWORK

OPERATOR_KEY_PAYERS = [Account.create() for _ in range(6)]
REFUND_KEY_ADDRESS = DEV_ADDRESSES[0]
TREASURY_SAFE_SETTING = f"PAY_TREASURY_SAFE_ADDRESS_{PRIMARY_CHAIN.environment_suffix}"
ALLOWANCE_MODULE_ADDRESS = "0xAA46724893dedD72658219405185Fb0Fc91e091C"
NATIVE_TOKEN_ADDRESS = "0x0000000000000000000000000000000000000000"
# The maintenance step runs once a minute; a little over two of them.
MAINTENANCE_WAIT_SECONDS = 150
# chains.toml local_fork: refund POL low 5, target 15; daily 30.
REFUND_POL_TARGET_WEI = 15 * NATIVE_UNIT_WEI
# chains.toml local_fork: sweeper POL low 1, target 3.
SWEEPER_POL_TARGET_WEI = 3 * NATIVE_UNIT_WEI
DRAINED_BALANCE_WEI = NATIVE_UNIT_WEI // 2
EXEC_TRANSACTION_SELECTOR = keccak(
    text="execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)"
)[:4]
SET_ALLOWANCE_SELECTOR = keccak(text="setAllowance(address,address,uint96,uint16,uint32)")[:4]

TREASURY_STATE: dict[str, str] = {}


async def read_key_state(context: ForkStack, address: str) -> tuple[str, str]:
    """(id, status) of the key's ``operator_key_states`` row; ("", "") without one."""
    row = await context.database.run_sql(
        f"SELECT id, status FROM operator_key_states WHERE operator_address = '{address}'",  # noqa: S608
    )
    key_id, _, status = row.partition("|")
    return key_id, status


async def count_operator_alerts(context: ForkStack, problem_key: str) -> int:
    statement = (
        "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
        f"AND data->>'problem_key' = '{problem_key}'"
    )
    return int(await context.database.run_sql(statement))


async def read_sweep_operator_addresses(context: ForkStack, invoice_ids: list[str]) -> dict[str, str]:
    """Invoice id to the key its last sweep was signed by."""
    quoted = ", ".join(f"'{invoice_id}'" for invoice_id in invoice_ids)
    rows = await context.database.run_sql(
        "SELECT DISTINCT ON (invoice_id) invoice_id, operator_address FROM outgoing_operations "  # noqa: S608
        f"WHERE kind = 'sweep' AND invoice_id IN ({quoted}) ORDER BY invoice_id, id DESC",
    )
    return dict(row.split("|") for row in rows.splitlines() if row)


async def read_transaction_sender(context: ForkStack, transaction_hash: str) -> str:
    transaction = await context.chain.call("eth_getTransactionByHash", transaction_hash)
    if not isinstance(transaction, dict):
        raise AssertionError(f"no transaction {transaction_hash}")
    return str(transaction["from"])


async def pay_pol_invoices_in_one_block(context: ForkStack, *, count: int, note: str) -> list[str]:
    """``count`` 2 POL invoices to fresh destinations, paid in one block by different payers; their ids, swept."""
    invoices = [
        await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=Account.create().address,
            note=f"{note} {index}",
        )
        for index in range(count)
    ]  # fmt: skip
    await context.chain.pause_mining()
    try:
        transaction_hashes = [
            await context.chain.send_transaction(
                sender=payer.address,
                to=str(invoice["deposit_address"]),
                value_wei=2 * NATIVE_UNIT_WEI,
            )
            for invoice, payer in zip(invoices, OPERATOR_KEY_PAYERS, strict=False)
        ]
        await context.chain.call("evm_mine")
    finally:
        await context.chain.resume_mining()
    for transaction_hash in transaction_hashes:
        await context.chain.wait_for_receipt(transaction_hash)
    invoice_ids = [str(invoice["id"]) for invoice in invoices]
    for invoice_id in invoice_ids:
        await context.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
        )
    return invoice_ids


async def scenario_sweeps_spread_over_the_sweeper_keys(context: ForkStack) -> dict[str, object]:
    """Three sweeps recorded together go to three different sweepers, each sent from its own key."""
    invoice_ids = await pay_pol_invoices_in_one_block(context, count=3, note="e2e sweeper pool")
    operator_by_invoice = await read_sweep_operator_addresses(context, invoice_ids)
    sweeper_addresses = {account.address for account in context.accounts.sweepers}
    CHECKS.require(
        set(operator_by_invoice.values()) <= sweeper_addresses,
        message=f"a sweep went to a key outside the sweeper pool: {operator_by_invoice}",
    )
    CHECKS.require(
        len(set(operator_by_invoice.values())) == 3, message=f"three sweeps, not three sweepers: {operator_by_invoice}"
    )
    senders = {}
    for invoice_id in invoice_ids:
        transaction_hash = await context.database.run_sql(
            "SELECT transaction_hash FROM outgoing_operations WHERE kind = 'sweep' "  # noqa: S608
            f"AND invoice_id = '{invoice_id}' ORDER BY id DESC LIMIT 1",
        )
        senders[invoice_id] = await read_transaction_sender(context, transaction_hash)
        CHECKS.require(
            senders[invoice_id].lower() == operator_by_invoice[invoice_id].lower(),
            message=f"{invoice_id}: sent by {senders[invoice_id]}, recorded for {operator_by_invoice[invoice_id]}",
        )
    return {"operator_by_invoice": operator_by_invoice}


async def ensure_treasury(context: ForkStack) -> str:
    """The run's treasury Safe: created through the watcher, configured, set up by its owner and funded (100 POL and
    50 USDC). Once per run; the address."""
    if "safe_address" in TREASURY_STATE:
        return TREASURY_STATE["safe_address"]
    owner_address = context.accounts.treasury_owner.address
    code, output = await context.compose.run_operator_cli(
        "treasury", "create-safe", "--chain", FORK_CHAIN_KEY, "--owner-address", owner_address
    )
    match = re.search(r"treasury Safe (0x[0-9a-fA-F]{40}): ", output)
    CHECKS.require(code == 0 and match is not None, message=f"create-safe: {output[-600:]}")
    safe_address = match.group(1) if match else ""

    async def has_safe_code() -> bool:
        return await context.chain.call("eth_getCode", safe_address, "latest") not in {"0x", "0x0"}

    await CHECKS.wait_until(
        description="treasury Safe code",
        read=has_safe_code,
        timeout_seconds=120,
    )
    again_code, again_output = await context.compose.run_operator_cli(
        "treasury", "create-safe", "--chain", FORK_CHAIN_KEY, "--owner-address", owner_address
    )
    CHECKS.require(
        again_code == 0 and f"treasury Safe {safe_address}: already deployed" in again_output,
        message=f"create-safe again did not find the same Safe: {again_output[-600:]}",
    )
    context.environment.write_setting(TREASURY_SAFE_SETTING, value=safe_address)
    await context.compose.run("up", "-d", "--no-deps", "--force-recreate", "watcher")
    batch_code, batch_output = await context.compose.run_operator_cli(
        "treasury", "setup-transactions", "--chain", FORK_CHAIN_KEY
    )
    # The batch is the indented object starting at its "version" key; the CLI's JSON log lines surround it.
    batch_start = batch_output.find('{\n  "version"')
    batch = json.JSONDecoder().raw_decode(batch_output, batch_start)[0] if batch_start >= 0 else {}
    # enableModule, four addDelegate (the refund key, three sweepers), six setAllowance (the refund key's POL, USDC
    # and USDT; each sweeper's POL).
    CHECKS.require(
        batch_code == 0 and len(batch.get("transactions", [])) == 1 + 4 + 3 + 3 and batch["meta"].get("checksum"),
        message=f"setup-transactions: {batch_output[-800:]}",
    )
    execute_code, execute_output = await context.compose.run_operator_cli(
        "treasury", "execute-setup", "--chain", FORK_CHAIN_KEY,
        "--owner-key-environment-variable", context.accounts.treasury_owner_key_setting,
    )  # fmt: skip
    CHECKS.require(execute_code == 0 and "done" in execute_output, message=f"execute-setup: {execute_output[-600:]}")
    nothing_code, nothing_output = await context.compose.run_operator_cli(
        "treasury", "setup-transactions", "--chain", FORK_CHAIN_KEY
    )
    CHECKS.require(
        nothing_code == 0 and "nothing to set up" in nothing_output, message=f"setup again: {nothing_output[-600:]}"
    )
    await context.chain.call("anvil_setBalance", safe_address, hex(100 * NATIVE_UNIT_WEI))
    await context.chain.fund_with_usdc(safe_address, base_units=50 * USDC_BASE_UNITS)
    TREASURY_STATE["safe_address"] = safe_address
    context.log.write("treasury_ready", safe_address=safe_address, setup_calls=len(batch["transactions"]))
    return safe_address


async def wait_for_final_top_up(context: ForkStack, *, recipient_address: str, asset_symbol: str, after_id: int) -> str:
    """The newest final top-up that filled ``recipient_address``, whichever key sent it."""
    return await CHECKS.wait_until(
        description=f"final {asset_symbol} top-up",
        read=lambda: context.database.run_sql(
            "SELECT id FROM outgoing_operations WHERE kind = 'top_up' AND status = 'final' "  # noqa: S608
            f"AND recipient_address = '{recipient_address}' AND asset_symbol = '{asset_symbol}' AND id > {after_id} "
            "ORDER BY id DESC LIMIT 1",
        ),
        timeout_seconds=MAINTENANCE_WAIT_SECONDS,
    )


async def read_last_operation_id(context: ForkStack) -> int:
    return int(await context.database.run_sql("SELECT coalesce(max(id), 0) FROM outgoing_operations"))


async def scenario_treasury_tops_up_a_drained_refund_key(context: ForkStack) -> dict[str, object]:
    """The refund key drained below its low mark: one top-up from the treasury Safe brings it back to its target."""
    safe_address = await ensure_treasury(context)
    refund_key_balance = await context.chain.read_native_balance(REFUND_KEY_ADDRESS)
    last_operation_id = await read_last_operation_id(context)
    safe_balance_before = await context.chain.read_native_balance(safe_address)
    await context.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(DRAINED_BALANCE_WEI))
    try:
        top_up_id = await wait_for_final_top_up(
            context, recipient_address=REFUND_KEY_ADDRESS, asset_symbol=NATIVE_SYMBOL, after_id=last_operation_id
        )
        topped_up_balance = await context.chain.read_native_balance(REFUND_KEY_ADDRESS)
        moved_wei = int(
            await context.database.run_sql(f"SELECT amount_base_units FROM outgoing_operations WHERE id = {top_up_id}")  # noqa: S608
        )
        safe_balance_after = await context.chain.read_native_balance(safe_address)
        CHECKS.require(
            REFUND_POL_TARGET_WEI - NATIVE_UNIT_WEI // 10 <= topped_up_balance <= REFUND_POL_TARGET_WEI,
            message=f"refund key holds {topped_up_balance} wei after the top-up, target {REFUND_POL_TARGET_WEI}",
        )
        CHECKS.require(
            safe_balance_before - safe_balance_after == moved_wei, message="the Safe lost other than the top-up"
        )
        top_up_count = int(
            await context.database.run_sql(
                f"SELECT count(*) FROM outgoing_operations WHERE kind = 'top_up' AND asset_symbol = '{NATIVE_SYMBOL}' "  # noqa: S608
                f"AND recipient_address = '{REFUND_KEY_ADDRESS}' AND id > {last_operation_id}",
            )
        )
        CHECKS.require(top_up_count == 1, message=f"{top_up_count} {NATIVE_SYMBOL} top-ups for one drain")
    finally:
        await context.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(refund_key_balance))
    return {"safe_address": safe_address, "top_up_operation": top_up_id, "moved_wei": moved_wei,
            "refund_key_usdc": await context.chain.read_usdc_balance(REFUND_KEY_ADDRESS)}  # fmt: skip


async def scenario_treasury_tops_up_a_sweeper_with_no_gas(context: ForkStack) -> dict[str, object]:
    """A sweeper at 0 POL cannot pay its own top-up's gas (2026-10-14: every new sweeper starts so): another key sends
    it with the sweeper's delegate signature, and the Safe fills the sweeper to its target with no send by hand."""
    safe_address = await ensure_treasury(context)
    sweeper = context.accounts.sweepers[0]
    sweeper_balance = await context.chain.read_native_balance(sweeper.address)
    last_operation_id = await read_last_operation_id(context)
    await context.chain.call("anvil_setBalance", sweeper.address, "0x0")
    try:
        top_up_id = await wait_for_final_top_up(
            context, recipient_address=sweeper.address, asset_symbol=NATIVE_SYMBOL, after_id=last_operation_id
        )
        sender_address, transaction_hash = (
            await context.database.run_sql(
                "SELECT o.operator_address || ' ' || a.transaction_hash FROM outgoing_operations o JOIN outgoing_attempts a "  # noqa: S608
                f"ON a.operation_id = o.id WHERE o.id = {top_up_id} AND a.receipt_succeeded ORDER BY a.id DESC LIMIT 1",
            )
        ).split()
        CHECKS.require(sender_address != sweeper.address, message=f"the empty sweeper sent its own top-up {top_up_id}")
        CHECKS.require(
            (await read_transaction_sender(context, transaction_hash)).lower() == sender_address.lower(),
            message=f"top-up {top_up_id} was not sent by its operation's key {sender_address}",
        )
        sweeper_balance_after = await context.chain.read_native_balance(sweeper.address)
        CHECKS.require(
            sweeper_balance_after == SWEEPER_POL_TARGET_WEI,
            message=f"sweeper holds {sweeper_balance_after} wei after the top-up, target {SWEEPER_POL_TARGET_WEI}",
        )
    finally:
        await context.chain.call("anvil_setBalance", sweeper.address, hex(sweeper_balance))
    return {"safe_address": safe_address, "top_up_operation": top_up_id, "sent_by": sender_address}


async def send_safe_call_as_owner(context: ForkStack, *, safe_address: str, to: str, data: bytes) -> None:
    signature = (
        bytes(12) + bytes.fromhex(context.accounts.treasury_owner.address.removeprefix("0x")) + bytes(32) + b"\x01"
    )
    call_data = EXEC_TRANSACTION_SELECTOR + encode(
        ["address", "uint256", "bytes", "uint8", "uint256", "uint256", "uint256", "address", "address", "bytes"],
        [to, 0, data, 0, 0, 0, 0, NATIVE_TOKEN_ADDRESS, NATIVE_TOKEN_ADDRESS, signature],
    )
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(
            sender=context.accounts.treasury_owner.address, to=safe_address, data="0x" + call_data.hex()
        ),
    )


async def scenario_treasury_allowance_exhausted_alerts_once(context: ForkStack) -> dict[str, object]:
    """The owner cuts the refund key's POL allowance below what it spent: drained, the key pulls nothing and one
    ``allowance_exhausted`` alert lands; ``execute-setup`` puts the allowance back."""
    safe_address = await ensure_treasury(context)
    key_id, _ = await read_key_state(context, REFUND_KEY_ADDRESS)
    problem_key = f"allowance_exhausted:{FORK_CHAIN_KEY}:{key_id}:{NATIVE_SYMBOL}"
    await send_safe_call_as_owner(
        context,
        safe_address=safe_address,
        to=ALLOWANCE_MODULE_ADDRESS,
        data=SET_ALLOWANCE_SELECTOR
        + encode(
            ["address", "address", "uint96", "uint16", "uint32"], [REFUND_KEY_ADDRESS, NATIVE_TOKEN_ADDRESS, 1, 1440, 0]
        ),
    )
    refund_key_balance = await context.chain.read_native_balance(REFUND_KEY_ADDRESS)
    last_operation_id = await read_last_operation_id(context)
    safe_balance_before = await context.chain.read_native_balance(safe_address)
    await context.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(DRAINED_BALANCE_WEI))
    try:
        await CHECKS.wait_until(description="allowance_exhausted alert", read=lambda: count_operator_alerts(context, problem_key),
                   timeout_seconds=MAINTENANCE_WAIT_SECONDS)  # fmt: skip
        await asyncio.sleep(75)  # another maintenance look: no second alert before the reminder, still no top-up
        alert_count = await count_operator_alerts(context, problem_key)
        top_ups = await context.database.run_sql(
            f"SELECT count(*) FROM outgoing_operations WHERE kind = 'top_up' AND asset_symbol = '{NATIVE_SYMBOL}' "  # noqa: S608
            f"AND recipient_address = '{REFUND_KEY_ADDRESS}' AND id > {last_operation_id}",
        )
        CHECKS.require(alert_count == 1, message=f"{alert_count} allowance_exhausted alerts, expected 1")
        CHECKS.require(top_ups == "0", message=f"{top_ups} {NATIVE_SYMBOL} top-ups past an exhausted allowance")
        CHECKS.require(
            await context.chain.read_native_balance(safe_address) == safe_balance_before,
            message="the Safe paid out past the allowance",
        )
    finally:
        await context.chain.call("anvil_setBalance", REFUND_KEY_ADDRESS, hex(refund_key_balance))
    execute_code, execute_output = await context.compose.run_operator_cli(
        "treasury", "execute-setup", "--chain", FORK_CHAIN_KEY,
        "--owner-key-environment-variable", context.accounts.treasury_owner_key_setting,
    )  # fmt: skip
    CHECKS.require(execute_code == 0 and "done" in execute_output, message=f"restore: {execute_output[-600:]}")
    return {"problem_key": problem_key, "alerts": alert_count}


async def scenario_sweeper_used_elsewhere_is_frozen(context: ForkStack) -> dict[str, object]:
    """A sweeper key sends a transaction of its own: frozen with one alert, later sweeps go to other keys, and
    ``operator unfreeze-key`` makes it active again for good."""
    sweeper = context.accounts.sweepers[2]
    await CHECKS.wait_until(
        description="the sweeper's nonce row",
        read=lambda: context.database.run_sql(
            f"SELECT next_nonce FROM operator_nonces WHERE operator_address = '{sweeper.address}'"
        ),
        timeout_seconds=MAINTENANCE_WAIT_SECONDS,
    )
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=sweeper.address, to=Account.create().address, value_wei=1),
    )

    async def is_sweeper_frozen() -> bool:
        return (await read_key_state(context, sweeper.address))[1] == "frozen"

    await CHECKS.wait_until(description="frozen sweeper", read=is_sweeper_frozen,
               timeout_seconds=MAINTENANCE_WAIT_SECONDS)  # fmt: skip
    key_id, _ = await read_key_state(context, sweeper.address)
    problem_key = f"operator_key_used_elsewhere:{FORK_CHAIN_KEY}:{key_id}"
    await CHECKS.wait_until(description="operator_key_used_elsewhere alert", read=lambda: count_operator_alerts(context, problem_key),
               timeout_seconds=60)  # fmt: skip
    list_code, list_output = await context.compose.run_operator_cli("operator", "list-keys", "--chain", FORK_CHAIN_KEY)
    CHECKS.require(list_code == 1 and "frozen" in list_output, message=f"list-keys: {list_output[-800:]}")
    invoice_ids = await pay_pol_invoices_in_one_block(context, count=3, note="e2e frozen sweeper")
    operator_by_invoice = await read_sweep_operator_addresses(context, invoice_ids)
    CHECKS.require(
        sweeper.address not in operator_by_invoice.values(), message=f"a frozen key swept: {operator_by_invoice}"
    )
    unfreeze_code, unfreeze_output = await context.compose.run_operator_cli(
        "operator", "unfreeze-key", "--chain", FORK_CHAIN_KEY, "--address", sweeper.address,
        "--reason", "e2e: that transaction was the owner's",
    )  # fmt: skip
    CHECKS.require(
        unfreeze_code == 0 and "active again" in unfreeze_output, message=f"unfreeze-key: {unfreeze_output[-600:]}"
    )
    await asyncio.sleep(75)  # a maintenance look past the unfreeze: the skipped nonce is not used elsewhere any more
    CHECKS.require(
        (await read_key_state(context, sweeper.address))[1] == "active", message="the unfrozen key was frozen again"
    )
    return {"frozen_key": key_id, "sweeps_meanwhile": operator_by_invoice,
            "alerts": await count_operator_alerts(context, problem_key)}  # fmt: skip


async def scenario_retired_sweeper_returns_to_the_treasury(context: ForkStack) -> dict[str, object]:
    """``operator retire-key``: no more sweeps for the key; its USDC and then its POL go back to the treasury Safe;
    ``setup-transactions`` then removes it as a delegate."""
    safe_address = await ensure_treasury(context)
    retired: LocalAccount = context.accounts.sweepers[1]
    await context.chain.fund_with_usdc(retired.address, base_units=5 * USDC_BASE_UNITS)
    baseline_operation_id = await read_last_operation_id(context)
    safe_usdc_before = await context.chain.read_usdc_balance(safe_address)
    safe_pol_before = await context.chain.read_native_balance(safe_address)
    retire_code, retire_output = await context.compose.run_operator_cli(
        "operator", "retire-key", "--chain", FORK_CHAIN_KEY, "--address", retired.address
    )
    CHECKS.require(retire_code == 0 and "retired" in retire_output, message=f"retire-key: {retire_output[-600:]}")
    invoice_ids = await pay_pol_invoices_in_one_block(context, count=2, note="e2e retired sweeper")
    operator_by_invoice = await read_sweep_operator_addresses(context, invoice_ids)
    CHECKS.require(
        retired.address not in operator_by_invoice.values(), message=f"a retired key swept: {operator_by_invoice}"
    )

    async def read_final_return(asset_symbol: str) -> str:
        return await context.database.run_sql(
            "SELECT amount_base_units FROM outgoing_operations WHERE kind = 'treasury_return' AND status = 'final' "  # noqa: S608
            f"AND operator_address = '{retired.address}' AND asset_symbol = '{asset_symbol}'",
        )

    usdc_returned = int(
        await CHECKS.wait_until(description="USDC return", read=lambda: read_final_return("USDC"), timeout_seconds=240)
    )
    pol_returned = int(
        await CHECKS.wait_until(
            description=f"{NATIVE_SYMBOL} return", read=lambda: read_final_return(NATIVE_SYMBOL), timeout_seconds=240
        )
    )
    CHECKS.require(await context.chain.read_usdc_balance(retired.address) == 0, message="the retired key kept USDC")
    CHECKS.require(
        usdc_returned == 5 * USDC_BASE_UNITS, message=f"{usdc_returned} USDC base units returned, expected 5 USDC"
    )

    # The same Safe can refill another key during the return. Compare its net balance with both movements.
    async def read_top_ups_from_treasury(asset_symbol: str) -> int:
        return int(
            await context.database.run_sql(
                "SELECT coalesce(sum(amount_base_units), 0) FROM outgoing_operations "  # noqa: S608
                f"WHERE chain_key = '{FORK_CHAIN_KEY}' AND kind = 'top_up' AND status = 'final' "
                f"AND asset_symbol = '{asset_symbol}' AND id > {baseline_operation_id}",
            )
        )

    CHECKS.require(
        await context.chain.read_usdc_balance(safe_address)
        - safe_usdc_before
        + await read_top_ups_from_treasury("USDC")
        == usdc_returned,
        message="the Safe did not get the USDC",
    )
    CHECKS.require(
        await context.chain.read_native_balance(safe_address)
        - safe_pol_before
        + await read_top_ups_from_treasury(NATIVE_SYMBOL)
        == pol_returned,
        message=f"the Safe did not get the {NATIVE_SYMBOL}",
    )
    CHECKS.require(
        await context.chain.read_native_balance(retired.address) < NATIVE_UNIT_WEI // 5,
        message="the retired key kept more than its gas reserve",
    )
    setup_code, setup_output = await context.compose.run_operator_cli(
        "treasury", "setup-transactions", "--chain", FORK_CHAIN_KEY
    )
    CHECKS.require(
        setup_code == 0 and f"removeDelegate({retired.address}" in setup_output,
        message=f"setup-transactions after retiring: {setup_output[-600:]}",
    )
    return {"usdc_returned": usdc_returned, "pol_returned_wei": pol_returned, "sweeps_meanwhile": operator_by_invoice}


class OperatorKeyScenarios:
    """The scenarios of the operator key pool and the treasury Safe, in the order they run."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(*OPERATOR_KEY_PAYERS)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_sweeps_spread_over_the_sweeper_keys": partial(
                scenario_sweeps_spread_over_the_sweeper_keys, self.stack
            ),
            "scenario_treasury_tops_up_a_drained_refund_key": partial(
                scenario_treasury_tops_up_a_drained_refund_key, self.stack
            ),
            "scenario_treasury_tops_up_a_sweeper_with_no_gas": partial(
                scenario_treasury_tops_up_a_sweeper_with_no_gas, self.stack
            ),
            "scenario_treasury_allowance_exhausted_alerts_once": partial(
                scenario_treasury_allowance_exhausted_alerts_once, self.stack
            ),
            "scenario_sweeper_used_elsewhere_is_frozen": partial(scenario_sweeper_used_elsewhere_is_frozen, self.stack),
            "scenario_retired_sweeper_returns_to_the_treasury": partial(
                scenario_retired_sweeper_returns_to_the_treasury, self.stack
            ),
        }
