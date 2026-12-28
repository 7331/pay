"""The treasury Safe of an e2e stack."""

import re

from eth_abi import encode
from eth_utils import keccak
from fork_stack import ForkStack
from json_documents import JsonDocuments

NATIVE_TOKEN_ADDRESS = "0x0000000000000000000000000000000000000000"
EXEC_TRANSACTION_SELECTOR = keccak(
    text="execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)"
)[:4]


class TreasurySafe:
    """Made and set up through the operator CLI on first use; the scenarios of a run share one."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JsonDocuments()
        self.address = ""

    async def ensure_ready(self) -> str:
        """The run's treasury Safe: created through the watcher, configured, set up by its owner and funded (100 POL and
        50 USDC). Once per run; the address."""
        if self.address:
            return self.address
        chain = self.stack.chain
        safe_address = await self.create()
        self.stack.environment.write_setting(
            f"PAY_TREASURY_SAFE_ADDRESS_{chain.network.environment_suffix}", value=safe_address
        )
        await self.stack.compose.run("up", "-d", "--no-deps", "--force-recreate", "watcher")
        setup_call_count = await self.check_setup_batch()
        execute_code, execute_output = await self.execute_setup()
        self.checks.require(
            execute_code == 0 and "done" in execute_output, message=f"execute-setup: {execute_output[-600:]}"
        )
        nothing_code, nothing_output = await self.run_treasury_command("setup-transactions")
        self.checks.require(
            nothing_code == 0 and "nothing to set up" in nothing_output, message=f"setup again: {nothing_output[-600:]}"
        )
        await chain.call("anvil_setBalance", safe_address, hex(100 * chain.network.native_unit_wei))
        await chain.fund_with_usdc(safe_address, base_units=50 * chain.network.usdc_base_units)
        self.address = safe_address
        self.stack.log.write("treasury_ready", safe_address=safe_address, setup_calls=setup_call_count)
        return safe_address

    async def create(self) -> str:
        """``treasury create-safe`` twice: the watcher deploys the Safe, and the second call finds it; its address."""
        owner_address = self.stack.accounts.treasury_owner.address
        code, output = await self.run_treasury_command("create-safe", "--owner-address", owner_address)
        match = re.search(r"treasury Safe (0x[0-9a-fA-F]{40}): ", output)
        self.checks.require(code == 0 and match is not None, message=f"create-safe: {output[-600:]}")
        safe_address = match.group(1) if match else ""

        async def has_safe_code() -> bool:
            return await self.stack.chain.call("eth_getCode", safe_address, "latest") not in {"0x", "0x0"}

        await self.checks.wait_until(has_safe_code, description="treasury Safe code", timeout_seconds=120)
        again_code, again_output = await self.run_treasury_command("create-safe", "--owner-address", owner_address)
        self.checks.require(
            again_code == 0 and f"treasury Safe {safe_address}: already deployed" in again_output,
            message=f"create-safe again did not find the same Safe: {again_output[-600:]}",
        )
        return safe_address

    async def check_setup_batch(self) -> int:
        """``treasury setup-transactions`` on a Safe with nothing set up; how many calls its batch holds."""
        batch_code, batch_output = await self.run_treasury_command("setup-transactions")
        batch = self.read_setup_batch(batch_output)
        transactions = self.documents.read_list(batch, "transactions") if "transactions" in batch else []
        # enableModule, four addDelegate (the refund key, three sweepers), six setAllowance (the refund key's POL, USDC
        # and USDT; each sweeper's POL).
        self.checks.require(
            batch_code == 0
            and len(transactions) == 1 + 4 + 3 + 3
            and bool(self.documents.read_object(batch, "meta").get("checksum")),
            message=f"setup-transactions: {batch_output[-800:]}",
        )
        return len(transactions)

    def read_setup_batch(self, command_output: str) -> dict[str, object]:
        """The batch is the indented object starting at its "version" key; the CLI's JSON log lines surround it. Its
        closing brace is the first one at the start of a line: a JSON text holds no line break inside a string."""
        batch_start = command_output.find('{\n  "version"')
        if batch_start < 0:
            return {}
        batch_lines, closing_brace, _ = command_output[batch_start:].partition("\n}")
        return self.documents.parse_object(batch_lines + closing_brace)

    async def execute_setup(self) -> tuple[int, str]:
        """``treasury execute-setup`` with the owner's key: the exit code and what it printed."""
        return await self.run_treasury_command(
            "execute-setup", "--owner-key-environment-variable", self.stack.accounts.treasury_owner_key_setting
        )

    async def run_treasury_command(self, command: str, *options: str) -> tuple[int, str]:
        chain_key = self.stack.chain.network.chain_key
        return await self.stack.compose.run_operator_cli("treasury", command, "--chain", chain_key, *options)

    async def send_call_as_owner(self, data: bytes, *, to: str) -> None:
        """A call of the Safe's own, sent and approved by its one owner."""
        owner_address = self.stack.accounts.treasury_owner.address
        signature = bytes(12) + bytes.fromhex(owner_address.removeprefix("0x")) + bytes(32) + b"\x01"
        call_data = EXEC_TRANSACTION_SELECTOR + encode(
            ["address", "uint256", "bytes", "uint8", "uint256", "uint256", "uint256", "address", "address", "bytes"],
            [to, 0, data, 0, 0, 0, 0, NATIVE_TOKEN_ADDRESS, NATIVE_TOKEN_ADDRESS, signature],
        )
        await self.stack.chain.wait_for_receipt(
            await self.stack.chain.send_transaction(sender=owner_address, to=self.address, data="0x" + call_data.hex()),
        )
