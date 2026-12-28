"""Fork e2e scenarios of ``polygon_fork_flow.py``: a deposit whose sweep a frozen token holds up."""

import asyncio
import time

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS


class FrozenTokenScenarios:
    """USDC blacklists the destination; the operator sweeps past it by hand."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.database = stack.database
        self.compose = stack.compose
        self.payer = stack.accounts.create()
        self.lapsed_payer = stack.accounts.create()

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
        """A frozen token holds up a whole deposit (2026-10-13): USDC blacklists the destination, so the sweep of a USDC
        invoice that also got 1 POL reverts and the invoice is ``is_sweep_blocked``. ``sweep-invoice --skip-token POL`` and
        ``--skip-token NOPE`` are refused; ``--skip-token USDC`` moves the POL and leaves the USDC, and the next sweep
        that lists USDC fails again, so the invoice is blocked again. Unblacklisted, a plain ``sweep-invoice`` moves the
        USDC and clears it."""
        destination = Account.create().address
        payer = self.payer.address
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
        # The USDC the skipped sweeps left was the invoice's own payment, never a late one (2026-10-13).
        self.checks.require(
            not invoice["has_late_payment"], message=f"{invoice_id}: the skipped USDC was flagged as a late payment"
        )
        return {"invoice_id": invoice_id, "sweeps_while_frozen": reblocked_invoice["sweeps"], "sweeps": invoice["sweeps"],
                "destination_usdc_base_units": destination_usdc_base_units}  # fmt: skip

    async def scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late(self) -> dict[str, object]:
        """The 2026-10-13 false late payment: a USDC invoice underpaid (and sent 1 POL besides) lapses, so it closes and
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
