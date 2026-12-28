"""Mixed-network scenarios 1 and 8 (e2e/mixed_network_flow.py), through the API: each network's own prices and terms."""

from datetime import UTC, datetime
from decimal import Decimal
import re

from eth_abi import decode
from eth_account import Account
from flow_command import Scenarios
from fork_chains import ForkChain
from fork_stack import ForkStack
import httpx
from json_documents import JsonDocuments
from network_choice import NetworkChoice

# Without a live price the quote refuses, so a chain's feed is read independently over the endpoints the API uses.
LATEST_ROUND_DATA_SELECTOR = "0xfeaf968c"
DECIMALS_SELECTOR = "0x313ce567"
# Public feeds move between the API's read and this one; a few percent still tells one network's feed from another's.
LIVE_PRICE_TOLERANCE = Decimal("0.03")


class NetworkQuoteScenarios:
    """An invoice on two networks takes the picked one's price, window and shortfall."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.api = stack.api
        self.database = stack.database
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.choice = NetworkChoice(stack)
        self.documents = JsonDocuments()

    def scenarios(self) -> Scenarios:
        return {
            "scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed": (
                self.scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed
            ),
            "scenario_each_network_takes_its_own_window_and_shortfall": (
                self.scenario_each_network_takes_its_own_window_and_shortfall
            ),
        }

    async def scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed(self) -> dict[str, object]:
        """1. The offered networks before and after the pick, and per-network prices (API)."""
        destination = Account.create().address
        symbols_by_chain = {self.polygon.chain_key: ["POL", "USDC"], self.arbitrum.chain_key: ["ETH", "USDC"]}
        pol_price = await self.read_live_feed_price_usd(self.polygon, feed_address=self.polygon.native_usd_feed_address)
        eth_price = await self.read_live_feed_price_usd(
            self.arbitrum, feed_address=self.arbitrum.native_usd_feed_address
        )
        self.checks.require(
            abs(pol_price - eth_price) > 1, message=f"POL {pol_price} and ETH {eth_price} cannot tell their feeds apart"
        )
        results: dict[str, object] = {"independent_pol_usd": str(pol_price), "independent_eth_usd": str(eth_price)}
        for first_chain, second_chain, native_symbol, native_price in (
            (self.arbitrum, self.polygon, "ETH", eth_price),
            (self.polygon, self.arbitrum, "POL", pol_price),
        ):
            accepted_assets = {
                chain.chain_key: symbols_by_chain[chain.chain_key] for chain in (first_chain, second_chain)
            }
            reply = await self.stack.http_client.post(
                f"{self.api.url}/invoices",
                headers=self.api.account_headers,
                json={
                    "price": {"amount": "7", "currency": "USD"},
                    "accepted_assets": accepted_assets,
                    "destination_address": destination,
                },
            )
            self.checks.require(reply.status_code == 201, message=f"account invoice: {reply.status_code} {reply.text}")
            invoice = reply.json()
            invoice_id = str(invoice["id"])
            # No network before the pick, though one is stored: the options carry them, the first one asked for first.
            await self.choice.check_nothing_to_pay_to_before_the_pick(invoice)
            offered_pairs = [
                (chain_key, symbol) for chain_key, symbols in accepted_assets.items() for symbol in symbols
            ]
            self.checks.require(
                self.choice.list_offered_pairs(invoice) == offered_pairs,
                message=f"offered {self.choice.list_offered_pairs(invoice)}",
            )
            self.checks.require(
                (await self.choice.read_invoice_row(invoice_id))["chain_key"] == first_chain.chain_key,
                message="stored chain key",
            )
            # Each network's own feed: the native coin by the independent reading, the stablecoin exactly at its peg.
            for chain, symbol, price in ((self.polygon, "POL", pol_price), (self.arbitrum, "ETH", eth_price)):
                self.check_close(
                    self.choice.read_option_amount(invoice, chain=chain, asset_symbol=symbol),
                    expected=Decimal(7) / price,
                    description=f"{symbol} on {chain.name} for $7",
                )
                usdc_amount = self.choice.read_option_amount(invoice, chain=chain, asset_symbol="USDC")
                self.checks.require(usdc_amount == Decimal("7.00"), message=f"USDC on {chain.name} is {usdc_amount}")
            # The pick prices on the picked network and stores it there.
            picked = await self.choice.pick_pair(invoice_id, chain=first_chain, asset_symbol=native_symbol)
            self.checks.require(
                picked.status_code == 200, message=f"pick {native_symbol}: {picked.status_code} {picked.text}"
            )
            picked_view = picked.json()
            self.checks.require(
                self.documents.read_value(picked_view, "chain", "id") == first_chain.chain_key,
                message=f"picked chain {picked_view['chain']}",
            )
            self.checks.require(
                picked_view["payment_options"] == [],
                message=f"still offers {picked_view['payment_options']} after the pick",
            )
            quote_price = self.documents.read_value(picked_view, "quote", "asset_price_usd")
            self.check_close(
                Decimal(str(quote_price)),
                expected=native_price,
                description=f"{native_symbol} quote price",
            )
            self.check_close(
                Decimal(str(picked_view["amount_due"])),
                expected=Decimal(7) / native_price,
                description=f"{native_symbol} amount due",
            )
            row = await self.choice.read_invoice_row(invoice_id)
            self.checks.require(
                row["chain_key"] == first_chain.chain_key and row["asset_symbol"] == native_symbol,
                message=f"stored {row}",
            )
            results[first_chain.name] = {
                "invoice_id": invoice_id,
                "amount_due": picked_view["amount_due"],
                "quote_price_usd": quote_price,
            }
        return results

    async def scenario_each_network_takes_its_own_window_and_shortfall(self) -> dict[str, object]:
        """8. Per-network defaults (API): the account saves 60 minutes and 0.5% on Polygon and 20 minutes and 2% on
        Arbitrum. An invoice offering both, made without terms, waits for the pick with the longer window, snapshots
        both, and on the pick takes the picked network's window (restarted from the pick) and shortfall; a settings
        change after it was made moves nothing; a one-network invoice takes its network's at once. Cleared at the
        end."""
        polygon_key, arbitrum_key = self.polygon.chain_key, self.arbitrum.chain_key
        await self.save_defaults({polygon_key: (3600, "0.5"), arbitrum_key: (1200, "2")})
        try:
            both = await self.create_account_invoice(accepted_assets={arbitrum_key: ["USDC"], polygon_key: ["USDC"]})
            created_at = datetime.fromisoformat(str(both["created_at"]))
            waiting_seconds = self.measure_window_seconds(both, since=created_at)
            self.checks.require(
                abs(waiting_seconds - 3600) < 5,
                message=f"the two-network invoice waits {waiting_seconds} s for the pick",
            )
            self.checks.require(
                re.fullmatch(r"inv_[0-9A-Za-z]+", str(both["id"])) is not None,
                message=f"not an invoice id: {both['id']}",
            )
            stored_terms_sql = f"payment_terms_by_chain -> '{arbitrum_key}'"
            snapshot = await self.database.run_sql(
                f"SELECT {stored_terms_sql} ->> 'lifetime_seconds', {stored_terms_sql} ->> 'accuracy_percent' FROM invoices WHERE id = '{both['id']}'",  # noqa: S608
            )
            stored_lifetime_text, stored_accuracy_text = snapshot.split("|")
            self.checks.require(
                stored_lifetime_text == "1200" and Decimal(stored_accuracy_text) == Decimal(2),
                message=f"the stored Arbitrum terms: {snapshot}",
            )
            # Changed after the invoice was made: the invoice keeps what it was made with.
            await self.save_defaults({arbitrum_key: (900, "1")})
            picked_at = datetime.now(UTC)
            picked = await self.choice.pick_pair(str(both["id"]), chain=self.arbitrum)
            self.checks.require(picked.status_code == 200, message=f"pick: {picked.status_code} {picked.text}")
            picked_account_view = await self.api.read_invoice(str(both["id"]))
            self.checks.require(
                Decimal(str(picked_account_view["underpayment_tolerance_percent"])) == Decimal(2),
                message=f"picked shortfall {picked_account_view['underpayment_tolerance_percent']}",
            )
            picked_window_seconds = self.measure_window_seconds(picked_account_view, since=picked_at)
            self.checks.require(
                abs(picked_window_seconds - 1200) < 10,
                message=f"the picked window is {picked_window_seconds} s, wanted 1200",
            )
            one = await self.create_account_invoice(accepted_assets={polygon_key: ["USDC"]})
            one_window_seconds = self.measure_window_seconds(one, since=datetime.fromisoformat(str(one["created_at"])))
            self.checks.require(
                Decimal(str(one["underpayment_tolerance_percent"])) == Decimal("0.5")
                and abs(one_window_seconds - 3600) < 5,
                message=f"the one-network invoice: {one['underpayment_tolerance_percent']}%, {one['expires_at']}",
            )
            return {"two_network_invoice_id": both["id"], "one_network_invoice_id": one["id"], "snapshot": snapshot}
        finally:
            await self.save_defaults({polygon_key: (None, None), arbitrum_key: (None, None)})

    async def save_defaults(self, terms_by_chain: dict[str, tuple[int | None, str | None]]) -> None:
        """The account's default window in seconds and shortfall in percent, by chain key; None clears one."""
        chain_settings = {
            chain_key: {"invoice_lifetime_seconds": lifetime_seconds, "underpayment_tolerance_percent": tolerance}
            for chain_key, (lifetime_seconds, tolerance) in terms_by_chain.items()
        }
        reply = await self.stack.http_client.patch(
            f"{self.api.url}/account", headers=self.api.account_headers, json={"chain_settings": chain_settings}
        )
        self.checks.require(reply.status_code == 200, message=f"PATCH /account: {reply.status_code} {reply.text}")

    async def create_account_invoice(self, **fields: object) -> dict[str, object]:
        reply = await self.stack.http_client.post(
            f"{self.api.url}/invoices",
            headers=self.api.account_headers,
            json={
                "price": {"amount": "3", "currency": "USD"},
                "destination_address": Account.create().address,
                **fields,
            },
        )
        self.checks.require(reply.status_code == 201, message=f"account invoice: {reply.status_code} {reply.text}")
        return reply.json()

    def measure_window_seconds(self, invoice: dict[str, object], *, since: datetime) -> float:
        return (datetime.fromisoformat(str(invoice["expires_at"])) - since).total_seconds()

    async def read_live_feed_price_usd(self, chain: ForkChain, *, feed_address: str) -> Decimal:
        """A Chainlink feed's answer read straight from the public endpoints the API reads, never through the fork."""
        failures: list[str] = []
        for rpc_url in chain.live_price_rpc_urls:
            try:
                async with httpx.AsyncClient(timeout=20) as public_client:
                    replies = [
                        (
                            await public_client.post(
                                rpc_url,
                                json={
                                    "jsonrpc": "2.0",
                                    "id": 1,
                                    "method": "eth_call",
                                    "params": [{"to": feed_address, "data": selector}, "latest"],
                                },
                            )
                        ).json()["result"]
                        for selector in (LATEST_ROUND_DATA_SELECTOR, DECIMALS_SELECTOR)
                    ]
            except (httpx.HTTPError, KeyError, ValueError) as error:
                failures.append(f"{rpc_url}: {type(error).__name__} {error}")
                continue
            answer = decode(["uint80", "int256", "uint256", "uint256", "uint80"], bytes.fromhex(replies[0][2:]))[1]
            return Decimal(answer).scaleb(-int(replies[1], 16))
        raise AssertionError(f"no live price for {feed_address} on {chain.name}: {failures}")

    def check_close(self, actual: Decimal, *, expected: Decimal, description: str) -> None:
        self.checks.require(
            abs(actual - expected) <= expected * LIVE_PRICE_TOLERANCE,
            message=f"{description}: {actual}, independent reading {expected}",
        )
