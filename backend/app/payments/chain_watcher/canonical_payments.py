from eth_utils import to_checksum_address

from app.infrastructure.evm_rpc_api.models import TransactionReceipt
from app.payments.chain_watcher.address_topic_encoder import AddressTopicEncoder
from app.payments.invoices.models import AttributedPayment, UnfinalPayment
from app.payments.settlements.moved_amount_reader import TRANSFER_TOPIC


class CanonicalPaymentFinder:
    """What a canonical receipt says a transaction paid an invoice, for the watcher's
    finality settlement."""

    def __init__(self) -> None:
        self.address_topic_encoder = AddressTopicEncoder()

    def find_canonical_payments(
        self,
        rows: list[UnfinalPayment],
        *,
        receipt: TransactionReceipt | None,
        block_timestamp_by_number: dict[int, int],
        senders_with_code: set[str],
    ) -> list[AttributedPayment]:
        """What a transaction pays the rows' invoice according to its canonical receipt, at the receipt's block and that
        block's header timestamp. Nothing when the receipt is missing (the transaction left the chain) or failed."""
        if receipt is None:
            return []
        return [
            AttributedPayment(
                invoice_id=rows[0].invoice_id,
                asset_symbol=rows[0].asset_symbol,
                transaction_hash=receipt.transaction_hash,
                log_index=log_index,
                transaction_index=receipt.transaction_index,
                sender=sender,
                sender_has_code=sender in senders_with_code,
                amount_base_units=amount,
                block_number=receipt.block_number,
                block_hash=receipt.block_hash,
                block_timestamp=block_timestamp_by_number[receipt.block_number],
            )
            for sender, amount, log_index in self.find_canonical_transfers(rows, receipt=receipt)
        ]

    def find_canonical_transfers(
        self, rows: list[UnfinalPayment], *, receipt: TransactionReceipt | None
    ) -> list[tuple[str, int, int]]:
        """Sender, amount and log index of each Transfer log of the invoice's token into its deposit, or for a native
        payment of the rows themselves."""
        if receipt is None or not receipt.succeeded:
            return []
        first_row = rows[0]
        if first_row.token_address is None:
            return [(row.sender, row.amount_base_units, row.log_index) for row in rows if row.sender is not None]
        deposit_topic = self.address_topic_encoder.encode_address_topic(first_row.deposit_address)
        return [
            (to_checksum_address("0x" + entry.topics[1][-40:]), amount, entry.log_index)
            for entry in receipt.logs
            if entry.address.lower() == first_row.token_address.lower()
            and len(entry.topics) == 3
            and entry.topics[0] == TRANSFER_TOPIC
            and entry.topics[2] == deposit_topic
            and (amount := int(entry.data, 16) if entry.data not in {"", "0x"} else 0)
        ]
