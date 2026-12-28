"""Browser end-to-end run on an anvil fork of Polygon mainnet (PLAN.md sections 0, 10 and 12). Run by hand when a page
or the flow behind it changes:

    uv run --project backend python e2e/browser_flow.py [--scratch-folder DIR] [--keep-stack]

The stack comes from e2e/fork_stack.py (the same one e2e/polygon_fork_flow.py drives through the API). Here headless
Chromium (Playwright) uses the pages the way people do: the account on / (with its Options sheet) at desktop width and
a visitor on / at phone width, the payer on /i/... at phone width (390 px) with a minimal EIP-1193 wallet injected as `window.ethereum`. The wallet
holds a fresh local key: it signs `eth_sendTransaction` and `personal_sign` in Python (bridged with `expose_function`) and
forwards everything else to the fork. The scenarios
(e2e/browser_scenarios.py joins them) each check the page, the API, balances and the recorded events:

The account is the one the stack signed up with a virtual passkey (its session cookie in the account's browser
context); its payout address is the operator's own, the only receiver the float refunds for.

"Create link" lands the maker on the invoice's own page (the address bar is the link) under a share overlay: a Dialog on
the account's desktop, a Drawer on the visitor's phone. Each run reads the link and its QR there and closes it; the maker
then sees the payer view with "This is what your payer sees" and no account tab bar, and a payer opening the link sees
neither.

1. Signed in on /, the New tab is current; the account submits an empty amount (the error shows under the amount,
   not by the button, and goes once it is typed), then makes a $5 USDC invoice with 15 minutes to pay in Options; the payer sees note, amounts, QR (decoded, the API's EIP-681 URI) and
   address, pays with the wallet button; the page goes confirming, then paid; USDC swept; paid and swept events.
2. The account makes a 3 EUR POL invoice on / (EUR in Options); the payer pays half by a direct send, sees underpaid with the rest,
   pays the rest with the wallet button; paid and swept.
3. Signed out on / at phone width, a visitor is refused without a receiver and below $1, then makes a $1 invoice to the
   operator's address in the default coins (POL, USDC, USDT, not every listed coin), with no account tab bar and a
   note behind "Add a note"; the share Drawer names the
   receiver and those coins; a tap on a coin through the open share Drawer selects nothing, after "Done" the coin
   commit stays disabled for the maker, a reload keeps the share icon and not the overlay, Back gives a fresh form,
   "Make another" a form that keeps the receiver; the payer selects USDC, goes back, selects
   POL and commits with the forward button ("Pay <amount> POL on Polygon", which also confirms the coin and network, so
   the send screen follows at once), then overpays 40 POL by a direct send; the excess goes back by itself once final,
   with nothing to sign, and the paid screen says in one sentence where it went, linked to the refund.
4. A POL invoice to the operator's address underpaid; while the payment window is open the page says what arrived
   and what is left and offers no refund (no button, no line); after it the account's /activity lists it under "Needs
   you", whose "Resolve" opens the overlay that offers that one sender and asks before refunding; the payer asks for
   the money back from the page, the wallet signs, the page says where it goes with nothing left to pay with, it lands
   back and the page shows it refunded, in one sentence naming the amount and the address.
5. Quantity link: the account sets "How many payers" to 2 in /'s Options and lands on /l/... under the share overlay; payer A picks
   USDC and pays from the wallet, payer B picks POL and pays; a third payer sees "Sold out" (light and dark) and the
   API refuses 400 `sold_out`; /activity's Links tab says "Sold 2 of 2" with both payers. Race: two slot requests at
   once for a quantity-1 link get exactly one invoice; the page says "All taken for now"; closed from /activity, the
   page says "Link closed".
6. Wrong coin (INC-001): a USDC-only invoice to the operator's address gets POL instead; within seconds the payer page
   says so in an Alert and the invoice stays awaiting payment with nothing received; once final the POL goes back to
   the payer by itself, in full, and /activity shows "Wrong coin received" with no button; once expired the rescan
   sweeps it, not late, and the sweep shows its coin. INC-001 replayed: POL into a closed deposit is swept as late,
   then `record-stray-payment-from-transaction` records it and it goes back by itself, once. On an invoice to someone
   else's address nothing goes back and both pages say the seller settles it.
7. "I've paid", with the watcher paused so the page cannot move on by itself: after a direct POL
   send, the check rereads the deposit, says the payment is on its way (or counted) and closes; then on a USDC-only
   invoice nothing shows yet, so it asks for the hash: a Tron-style id doesn't look like a Polygon hash, a random 0x
   hash isn't on the chain, a send to another address says so, and the hash of 30 POL sent to this deposit records it
   as wrong-coin money, which goes back by itself once the watcher runs again. The one-coin confirm (the coin row
   picked, "Pay 25.00 USDC on Polygon") and the sheet are shot at 360, 390 and 430 px and on a desktop, the confirm
   dark too.
8. The send lock survives a reload (2026-10-12): a copy, the page hidden and shown again, and a muted line points at
   "I've paid"; then, with the watcher paused, the wallet pays and the page is reloaded: still "Waiting for
   confirmation…", no live "Pay with wallet", the QR dimmed and "Your payment is on its way"; the watcher resumes and
   it counts once. A reload after a wallet send that reverted on chain, or one the wallet sent to another address,
   clears the lock and says so.

9. Watcher silence: with the watcher stopped, the API records one "Needs the operator" alert (`watcher_not_ticking`)
   on the operator's account about two minutes later, then the watcher starts again.

10. Settings on a 375 px phone (in Chromium: WebKit sends no Secure cookie to http://localhost): the groups read Getting
   paid, Payer page, Security, Connect, Records, and every row's sheet lies within the screen (no element past an edge,
   no sideways scroll, the export sheet with both dates filled); the Coins and networks sheet refuses a 3-minute window
   under its field, says the network counts a payment at its finalized block (no count to set), and saves 45 minutes
   and 2.5% (typed "2,5");
   an invoice made on / with Options left empty, an API invoice and a quantity link's payer invoice without terms take
   them, an API invoice naming 10 minutes and 0.5% keeps its own; an unknown network is refused; the defaults are
   cleared at the end. Every sheet the other scenarios open (options and coins on /, the share overlay, "I've paid",
   the link and invoice Drawers on /activity) is checked the same way at its page's width.

Screenshots of each key moment, the log and the results go to the scratch folder. Nothing is sent to a real network.
"""

import sys

from browser_scenarios import BrowserScenarios
from flow_command import FlowCommand
from fork_stack import ForkStack
from playwright.async_api import async_playwright
import uvloop


class BrowserFlow:
    """One run: the stack, and one Chromium for every scenario."""

    def __init__(self) -> None:
        self.command = FlowCommand(flow_name="browser_flow", description=(__doc__ or "").splitlines()[0])

    async def run(self) -> int:
        """The process exit code."""
        options = self.command.parse_options()
        stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                scenarios = self.command.select_scenarios(
                    BrowserScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
                )
                return await stack.run_scenarios(scenarios, browser=browser)
            finally:
                await browser.close()


if __name__ == "__main__":
    sys.exit(uvloop.run(BrowserFlow().run()))
