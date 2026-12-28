from collections.abc import Sequence

from eth_utils import to_checksum_address
from pydantic import JsonValue

from app.infrastructure.evm_rpc_api.models import LogEntry, TransactionReceipt
from app.payments.invoices.models import AttributedPayment, UnfinalPayment, WatchedDeposit
from app.payments.settlements.moved_amount_reader import TRANSFER_TOPIC
from app.payments.static_deposit_addresses.models import StaticDepositTransfer

ADDRESSES_PER_LOG_FILTER = 100
# An endpoint that cannot serve this many blocks a read would make a catch-up crawl, so the next one is tried. Five
# such ranges a tick still outrun Polygon's 2 s blocks many times over.
MINIMUM_LOG_RANGE_BLOCKS = 100


class TransferLogReader:
    """Reads ERC-20 Transfer logs: which invoice or static deposit address each one paid, how much and from whom."""

    def encode_address_topic(self, address: str) -> str:
        """The address as an indexed event topic, 32 bytes of lower case hex."""
        return "0x" + "0" * 24 + address.lower().removeprefix("0x")

    def build_transfer_topics(self, recipient_addresses: Sequence[str]) -> list[JsonValue]:
        """The ``eth_getLogs`` topics of every Transfer into one of the addresses."""
        return [TRANSFER_TOPIC, None, [self.encode_address_topic(address) for address in recipient_addresses]]

    def read_topic_address(self, topic: str) -> str:
        return to_checksum_address("0x" + topic[-40:])

    def read_amount(self, entry: LogEntry) -> int:
        return int(entry.data, 16) if entry.data not in {"", "0x"} else 0

    def select_watched_transfers(
        self,
        log_entries: list[LogEntry],
        *,
        deposit_by_address: dict[str, WatchedDeposit],
        asset_symbol_by_token: dict[str, str],
    ) -> list[tuple[WatchedDeposit, LogEntry]]:
        """The Transfer log entries of a configured token into a watched deposit with a nonzero amount, each with its
        deposit, in the order read. Both dicts are keyed by lower case address."""
        return [
            (deposit, entry)
            for entry in log_entries
            if (deposit := deposit_by_address.get(self.read_topic_address(entry.topics[2]).lower())) is not None
            and entry.address.lower() in asset_symbol_by_token
            and self.read_amount(entry) > 0
        ]

    def split_into_payments_and_stray_payments(
        self,
        watched_transfers: list[tuple[WatchedDeposit, LogEntry]],
        *,
        timestamp_by_block_number: dict[int, int],
        senders_with_code: set[str],
        asset_symbol_by_token: dict[str, str],
    ) -> tuple[list[AttributedPayment], list[AttributedPayment]]:
        """A transfer in the deposit's own token is a payment, one in any other configured token a stray payment
        (INC-001)."""
        payments: list[AttributedPayment] = []
        stray_payments: list[AttributedPayment] = []
        for deposit, entry in watched_transfers:
            sender = self.read_topic_address(entry.topics[1])
            transfer = AttributedPayment(
                invoice_id=deposit.invoice_id,
                asset_symbol=asset_symbol_by_token[entry.address.lower()],
                transaction_hash=entry.transaction_hash,
                log_index=entry.log_index,
                transaction_index=entry.transaction_index,
                sender=sender,
                sender_has_code=sender in senders_with_code,
                amount_base_units=self.read_amount(entry),
                block_number=entry.block_number,
                block_hash=entry.block_hash,
                block_timestamp=timestamp_by_block_number[entry.block_number],
            )
            if deposit.token_address is not None and entry.address.lower() == deposit.token_address.lower():
                payments.append(transfer)
            else:
                stray_payments.append(transfer)
        return payments, stray_payments

    def select_canonical_logs(self, row: UnfinalPayment, *, receipt: TransactionReceipt) -> list[LogEntry]:
        """The receipt's Transfer logs of the row's token into its deposit with a nonzero amount; none for a native
        row."""
        return [
            entry
            for entry in receipt.logs
            if row.token_address is not None
            and entry.address.lower() == row.token_address.lower()
            and len(entry.topics) == 3
            and entry.topics[0] == TRANSFER_TOPIC
            and entry.topics[2] == self.encode_address_topic(row.deposit_address)
            and self.read_amount(entry) > 0
        ]

    def list_canonical_senders(self, rows: list[UnfinalPayment], *, receipt: TransactionReceipt | None) -> set[str]:
        """Who sent what ``find_canonical_payments`` finds."""
        if receipt is None or not receipt.succeeded:
            return set()
        if rows[0].token_address is None:
            return {row.sender for row in rows if row.sender is not None}
        return {
            self.read_topic_address(entry.topics[1]) for entry in self.select_canonical_logs(rows[0], receipt=receipt)
        }

    def find_canonical_payments(
        self,
        rows: list[UnfinalPayment],
        *,
        receipt: TransactionReceipt | None,
        block_timestamp_by_number: dict[int, int],
        senders_with_code: set[str],
    ) -> list[AttributedPayment]:
        """What a transaction pays the rows' invoice according to its canonical receipt: the Transfer logs of the
        invoice's token into its deposit, or for a native payment the transaction itself, at the receipt's block and
        that block's header timestamp. Nothing when the receipt is missing (the transaction left the chain) or
        failed."""
        if receipt is None or not receipt.succeeded:
            return []
        block_timestamp = block_timestamp_by_number[receipt.block_number]
        first_row = rows[0]
        if first_row.token_address is None:
            return [
                AttributedPayment(
                    invoice_id=row.invoice_id,
                    asset_symbol=row.asset_symbol,
                    transaction_hash=receipt.transaction_hash,
                    log_index=row.log_index,
                    transaction_index=receipt.transaction_index,
                    sender=row.sender,
                    sender_has_code=row.sender in senders_with_code,
                    amount_base_units=row.amount_base_units,
                    block_number=receipt.block_number,
                    block_hash=receipt.block_hash,
                    block_timestamp=block_timestamp,
                )
                for row in rows
                if row.sender is not None
            ]
        return [
            AttributedPayment(
                invoice_id=first_row.invoice_id,
                asset_symbol=first_row.asset_symbol,
                transaction_hash=receipt.transaction_hash,
                log_index=entry.log_index,
                transaction_index=receipt.transaction_index,
                sender=(sender := self.read_topic_address(entry.topics[1])),
                sender_has_code=sender in senders_with_code,
                amount_base_units=self.read_amount(entry),
                block_number=receipt.block_number,
                block_hash=receipt.block_hash,
                block_timestamp=block_timestamp,
            )
            for entry in self.select_canonical_logs(first_row, receipt=receipt)
        ]

    def list_static_deposit_transfers(self, log_entries: list[LogEntry]) -> list[StaticDepositTransfer]:
        """An endpoint may repeat a log across ranges or answers; each (transaction, log index) is one transfer."""
        transfers: list[StaticDepositTransfer] = []
        seen_log_keys: set[tuple[str, int]] = set()
        for entry in log_entries:
            log_key = (entry.transaction_hash.lower(), entry.log_index)
            if log_key in seen_log_keys or len(entry.topics) < 3 or (amount := self.read_amount(entry)) == 0:
                continue
            seen_log_keys.add(log_key)
            transfers.append(
                StaticDepositTransfer(
                    deposit_address=self.read_topic_address(entry.topics[2]),
                    token_address=to_checksum_address(entry.address),
                    transaction_hash=entry.transaction_hash,
                    log_index=entry.log_index,
                    sender=self.read_topic_address(entry.topics[1]),
                    amount_base_units=amount,
                    block_number=entry.block_number,
                )
            )
        return transfers
