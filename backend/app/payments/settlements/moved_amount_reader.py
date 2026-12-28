from eth_abi import decode
from eth_utils import keccak, to_checksum_address

from app.infrastructure.evm_rpc_api.models import NativeTransfer, TransactionReceipt
from app.payments.settlements.tables import OutgoingOperation

TRANSFER_TOPIC = "0x" + keccak(text="Transfer(address,address,uint256)").hex()


class MovedAmountReader:
    """Reads from a receipt what a transaction moved to an operation's recipient."""

    def read_moved_by_own_transaction(self, operation: OutgoingOperation, *, receipt: TransactionReceipt) -> int:
        """A native refund moved its value when the receipt succeeded; a token refund moved what its Transfer log says."""
        if operation.token_address is None:
            if operation.amount_base_units is None:
                raise ValueError(f"{operation.kind.value} {operation.id} lacks its amount")
            return operation.amount_base_units
        moved = 0
        for log_entry in receipt.logs:
            if log_entry.address != operation.token_address or len(log_entry.topics) != 3:
                continue
            if log_entry.topics[0] != TRANSFER_TOPIC:
                continue
            if to_checksum_address("0x" + log_entry.topics[2][-40:]) == operation.recipient_address:
                (amount,) = decode(["uint256"], bytes.fromhex(log_entry.data.removeprefix("0x")))
                moved += amount
        return moved

    def read_moved_by_other_transaction(
        self, operation: OutgoingOperation, *, transaction: NativeTransfer, receipt: TransactionReceipt
    ) -> int:
        """What a transaction someone else sent moved to the refund's recipient: a direct native transfer's value, or
        the token's Transfer logs to the recipient."""
        if operation.token_address is not None:
            return self.read_moved_by_own_transaction(operation, receipt=receipt)
        return transaction.value if transaction.recipient == operation.recipient_address else 0
