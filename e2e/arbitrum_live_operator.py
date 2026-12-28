"""The operator key's own sends on live Arbitrum One."""

from arbitrum_live_chain import ArbitrumLiveChain
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
from live_database import LiveDatabase
from live_flow_log import LiveFlowLog

# chains.toml key: the operator_nonces and outgoing_operations rows and the invoices' network.
CHAIN_KEY = "arbitrum"


class ArbitrumLiveOperator:
    """Allocates each nonce in Postgres before signing, exactly as the watcher does."""

    def __init__(
        self, account: LocalAccount, *, chain: ArbitrumLiveChain, database: LiveDatabase, log: LiveFlowLog
    ) -> None:
        self.account = account
        self.chain = chain
        self.database = database
        self.log = log
        self.checks = FlowChecks()

    async def send(self, *, destination: str, amount_wei: int, call_data: bytes = b"") -> str:
        transaction = await self.chain.prepare_transaction(
            self.account, destination=destination, amount_wei=amount_wei, call_data=call_data
        )
        rows = await self.database.fetch_rows(
            "UPDATE operator_nonces SET next_nonce = next_nonce + 1 WHERE chain_key = %s AND operator_address = %s "
            "RETURNING next_nonce - 1",
            parameters=(CHAIN_KEY, self.account.address),
        )
        self.checks.require(len(rows) == 1, message="watcher has not adopted Arbitrum operator nonce")
        transaction["nonce"] = int(rows[0][0])
        # No fallthrough retry at a fresh nonce: on a broadcast outage this exact nonce must be recovered next run.
        return await self.chain.broadcast_until_mined(self.account, transaction=transaction)

    async def recover_unused_nonces(self) -> None:
        latest_nonce = await self.chain.read_quantity("eth_getTransactionCount", self.account.address, "latest")
        pending_nonce = await self.chain.read_pending_nonce(self.account.address)
        rows = await self.database.fetch_rows(
            "SELECT next_nonce FROM operator_nonces WHERE chain_key=%s AND operator_address=%s",
            parameters=(CHAIN_KEY, self.account.address),
        )
        self.checks.require(len(rows) == 1, message="Arbitrum operator nonce is not initialized")
        allocated_nonce = int(rows[0][0])
        self.checks.require(latest_nonce <= allocated_nonce, message="operator nonce advanced outside its allocator")
        self.checks.require(
            latest_nonce == pending_nonce, message="operator has a pending transaction; finish it before this run"
        )
        for nonce in range(latest_nonce, allocated_nonce):
            assigned = await self.database.fetch_rows(
                "SELECT id FROM outgoing_operations WHERE chain_key=%s AND operator_address=%s AND nonce=%s",
                parameters=(CHAIN_KEY, self.account.address, nonce),
            )
            self.checks.require(
                not assigned, message="allocated nonce belongs to a gateway operation; refusing to replace it"
            )
            transaction = await self.chain.prepare_transaction(
                self.account, destination=self.account.address, amount_wei=0
            )
            transaction["nonce"] = nonce
            transaction_hash = await self.chain.broadcast_until_mined(self.account, transaction=transaction)
            self.log.write("unused_operator_nonce_filled", transaction=transaction_hash)

    async def require_idle_with_float(self) -> None:
        """Refuses the run while the watcher still sends from this key or the float is too small."""
        active = await self.database.fetch_rows(
            "SELECT count(*) FROM outgoing_operations WHERE chain_key=%s AND operator_address=%s AND status = ANY(%s)",
            parameters=(CHAIN_KEY, self.account.address, ["pending", "waiting_for_float", "broadcast", "mined"]),
        )
        self.checks.require(active[0][0] == 0, message="operator has active Arbitrum operations")
        self.checks.require(
            await self.chain.read_native_balance(self.account.address) > 2 * 10**15,
            message="ETH float too small for live run",
        )
        self.checks.require(
            await self.chain.read_token_balance(self.account.address, symbol="USDC") >= 5_500_000,
            message="USDC float too small for live run",
        )
        self.checks.require(
            await self.chain.read_token_balance(self.account.address, symbol="USDT") >= 2_000_000,
            message="USDT float too small for live run",
        )
