"""The operator key's own sends on live Polygon, at nonces from the gateway's allocator (2026-10-13)."""

from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
import httpx
from live_database import LiveDatabase
from live_flow_log import LiveFlowLog
from polygon_live_chain import RPC_URLS, PolygonLiveChain

# chains.toml key: the operator_nonces and outgoing_operations rows and the invoices' network.
CHAIN_KEY = "polygon"
ACTIVE_OPERATION_STATUSES = ("pending", "waiting_for_float", "broadcast", "mined")


class PolygonLiveOperator:
    """Takes each nonce as the watcher does, so the watcher's leak check never sees one it did not hand out, and leaves
    none taken but unused: with no sweeper keys the refund key signs every sweep, and one gap would stall them all."""

    def __init__(
        self, account: LocalAccount, *, chain: PolygonLiveChain, database: LiveDatabase, log: LiveFlowLog
    ) -> None:
        self.account = account
        self.chain = chain
        self.database = database
        self.log = log
        self.checks = FlowChecks()

    async def read_latest_nonce(self) -> int:
        """The highest ``latest`` count any endpoint answers: a lagging node's lower one would look like an unused
        nonce."""
        counts = []
        for rpc_url in RPC_URLS:
            request_body = {"jsonrpc": "2.0", "id": 1, "method": "eth_getTransactionCount",
                            "params": [self.account.address, "latest"]}  # fmt: skip
            try:
                reply = (await self.chain.http_client.post(rpc_url, json=request_body)).json()
                counts.append(int(str(reply["result"]), 16))
            except (httpx.HTTPError, ValueError, KeyError):
                continue
        self.checks.require(bool(counts), message="no RPC answered the operator's nonce")
        return max(counts)

    async def read_next_nonce(self) -> int:
        rows = await self.database.fetch_rows(
            "SELECT next_nonce FROM operator_nonces WHERE chain_key = %s AND operator_address = %s",
            parameters=(CHAIN_KEY, self.account.address),
        )
        self.checks.require(
            len(rows) == 1, message="the operator key has no operator_nonces row: let the watcher adopt it first"
        )
        return int(rows[0][0])

    async def allocate_nonce(self) -> int:
        """The runner's order: the nonce is committed taken (autocommit) before anything is signed with it."""
        ((nonce,),) = await self.database.fetch_rows(
            "UPDATE operator_nonces SET next_nonce = next_nonce + 1 WHERE chain_key = %s AND operator_address = %s "
            "RETURNING next_nonce - 1", parameters=(CHAIN_KEY, self.account.address),
        )  # fmt: skip
        return int(nonce)

    async def fill_unused_nonce(self, nonce: int) -> None:
        """A 0-value transfer of the operator to itself at a nonce taken but never sent, so the nonces after it can
        mine. A failure is logged, not raised: the next run's ``prepare_nonces`` fills it."""
        try:
            filler_hash = await self.chain.send_native(self.account, to=self.account.address, value_wei=0, nonce=nonce)
        except Exception as error:  # noqa: BLE001 (any failure leaves it to the next run)
            self.log.write("unused_operator_nonce_fill_failed", nonce=nonce, error=f"{type(error).__name__}: {error}")
            return
        self.log.write("unused_operator_nonce_filled", nonce=nonce, transaction=filler_hash)

    async def send(self, *, to: str, value_wei: int, call_data: bytes = b"") -> str:
        """An operator send at a nonce from the allocator, waited until mined. Fees and gas are read first, so an RPC
        error or a reverting estimate takes no nonce; anything failing between taking the nonce and a broadcast some
        endpoint accepted fills that nonce at once. With no sweeper keys the refund key signs every sweep, so an
        unused nonce would hold all of them back."""
        _, maximum_fee, tip = await self.chain.read_fees()
        gas = (
            await self.chain.estimate_call_gas(self.account, to=to, value_wei=value_wei, call_data=call_data)
            if call_data
            else await self.chain.estimate_transfer_gas(self.account, to=to, value_wei=value_wei)
        )
        nonce = await self.allocate_nonce()
        try:
            raw_transaction, transaction_hash = self.chain.sign_transaction(
                self.account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=tip, gas=gas,
                call_data=call_data,
            )  # fmt: skip
            answers = await self.chain.broadcast_to_every_rpc(raw_transaction)
            self.checks.require(
                any(answer == "accepted" or "already known" in answer.lower() for answer in answers.values()),
                message=f"no endpoint accepted the operator's send at nonce {nonce}: {answers}",
            )
        except BaseException:  # Ctrl-C included: the nonce is taken and nothing went out
            await self.fill_unused_nonce(nonce)
            raise
        await self.chain.wait_for_receipt(transaction_hash)
        self.chain.mined_nonces[self.account.address] = nonce
        return transaction_hash

    async def prepare_nonces(self) -> str | None:
        """None when the operator key may send; else why the run must not start. The chain is read before the row, as
        the watcher's leak check does. A nonce between them that no active operation holds was taken by a crashed run
        and never sent, or abandoned by an ended one: a 0-value transfer to itself uses it, so the nonces after it can
        mine."""
        latest_nonce = await self.read_latest_nonce()
        next_nonce_of_row = await self.read_next_nonce()
        if latest_nonce > next_nonce_of_row:
            return (f"the operator key's latest nonce {latest_nonce} is past the allocator's {next_nonce_of_row}: it was "
                    "used outside the gateway, and the watcher freezes it")  # fmt: skip
        held_rows = await self.database.fetch_rows(
            "SELECT nonce FROM outgoing_operations WHERE chain_key = %s AND operator_address = %s AND nonce >= %s "
            "AND status = ANY(%s)",
            parameters=(CHAIN_KEY, self.account.address, latest_nonce, list(ACTIVE_OPERATION_STATUSES)),
        )
        held_nonces = {int(nonce) for (nonce,) in held_rows}
        for nonce in range(latest_nonce, next_nonce_of_row):
            if nonce in held_nonces:
                continue
            filler_hash = await self.chain.send_native(self.account, to=self.account.address, value_wei=0, nonce=nonce)
            self.log.write("unused_operator_nonce_filled", nonce=nonce, transaction=filler_hash)
        return None

    async def count_operations_in_flight(self) -> int:
        ((in_flight,),) = await self.database.fetch_rows(
            "SELECT count(*) FROM outgoing_operations WHERE status = ANY(%s)",
            parameters=(list(ACTIVE_OPERATION_STATUSES),),
        )
        return in_flight
