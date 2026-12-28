"""JSON-RPC results read into ``models.py`` models: every value's JSON type checked, never converted."""

from collections.abc import Sequence

from eth_utils import to_checksum_address
import httpx
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockTransactions,
    JSONRPCError,
    LogEntry,
    MinedTransaction,
    NativeTransfer,
    TransactionReceipt,
)

# EIP-7702 delegation designator: 0xef0100 || address, 23 bytes.
EIP7702_DESIGNATOR_PREFIX = "ef0100"
EIP7702_DESIGNATOR_HEX_LENGTH = 46
# Strict: a JSON number is not text, and text is not a number.
TEXT_ADAPTER = TypeAdapter(str, config=ConfigDict(strict=True))
OBJECT_ADAPTER = TypeAdapter(dict[str, object], config=ConfigDict(strict=True))
LIST_ADAPTER = TypeAdapter(list[object], config=ConfigDict(strict=True))


class EVMReplyParser:
    """Reads blocks, transactions, receipts and logs out of decoded JSON; a value of another JSON type than the method
    returns raises ``httpx.RemoteProtocolError``."""

    def hex_to_int(self, value: object) -> int:
        try:
            text = TEXT_ADAPTER.validate_python(value)
        except ValidationError:
            raise httpx.RemoteProtocolError(f"expected a hex quantity, got {type(value).__name__}") from None
        if not text.startswith("0x"):
            raise httpx.RemoteProtocolError(f"expected a hex quantity, got {type(value).__name__}")
        try:
            return int(text, 16)
        except ValueError:
            raise httpx.RemoteProtocolError(f"expected a hex quantity, got {text[:100]!r}") from None

    def hex_to_bytes(self, value: object) -> bytes:
        text = self.read_text(value)
        try:
            return bytes.fromhex(text.removeprefix("0x"))
        except ValueError:
            raise httpx.RemoteProtocolError(f"expected hex bytes, got {text[:100]!r}") from None

    def parse_address(self, value: object) -> str:
        text = self.read_text(value)
        try:
            return to_checksum_address(text)
        except ValueError:
            raise httpx.RemoteProtocolError(f"expected an address, got {text[:100]!r}") from None

    def read_text(self, value: object) -> str:
        try:
            return TEXT_ADAPTER.validate_python(value)
        except ValidationError:
            raise httpx.RemoteProtocolError(f"expected a string, got {type(value).__name__}") from None

    def read_object(self, value: object) -> dict[str, object]:
        try:
            return OBJECT_ADAPTER.validate_python(value)
        except ValidationError:
            raise httpx.RemoteProtocolError(f"expected an object, got {type(value).__name__}") from None

    def read_list(self, value: object) -> list[object]:
        try:
            return LIST_ADAPTER.validate_python(value)
        except ValidationError:
            raise httpx.RemoteProtocolError(f"expected a list, got {type(value).__name__}") from None

    def find_error(self, reply: dict[str, object]) -> JSONRPCError | None:
        """The ``error`` member of one reply; some nodes send plain text there instead of an object."""
        if (error := reply.get("error")) is None:
            return None
        try:
            fields = OBJECT_ADAPTER.validate_python(error)
        except ValidationError:
            fields = {"message": error}
        code = fields.get("code")
        match code:
            case list() | dict():
                # No node means one of its error codes by that, and it cannot be looked up among them.
                code = str(code)
        return JSONRPCError.model_validate({"code": code, "message": str(fields.get("message", error)).lower()})

    def read_batch_replies(self, reply: object) -> list[dict[str, object]] | None:
        """A batch's replies as received. None when the reply is not a list: an endpoint answers a bad batch with one
        error object."""
        try:
            entries = LIST_ADAPTER.validate_python(reply)
        except ValidationError:
            return None
        return [self.read_object(entry) for entry in entries]

    def match_batch_replies(
        self, replies: list[dict[str, object]], *, request_ids: Sequence[JsonValue]
    ) -> list[dict[str, object]] | None:
        """The replies in request order, matched by ``id``, since JSON-RPC 2.0 lets a server answer in any order
        (https://www.jsonrpc.org/specification#batch). None unless every request has exactly one reply: a result must
        never be read as another request's answer."""
        matched: list[dict[str, object]] = []
        for request_id in request_ids:
            answers = [entry for entry in replies if entry.get("id") == request_id]
            if len(answers) != 1:
                return None
            matched.extend(answers)
        return matched

    def is_contract_code(self, code_hex: str) -> bool:
        """Non-empty code other than an EIP-7702 delegation designator, ``0xef0100`` then a 20-byte address
        (https://eips.ethereum.org/EIPS/eip-7702): that marks an externally owned account, not a contract."""
        if (code := code_hex.lower().removeprefix("0x")) in {"", "0"}:
            return False
        return not (len(code) == EIP7702_DESIGNATOR_HEX_LENGTH and code.startswith(EIP7702_DESIGNATOR_PREFIX))

    def parse_block_head(self, value: object) -> BlockHead:
        block = self.read_object(value)
        base_fee = block.get("baseFeePerGas")
        return BlockHead(
            number=self.hex_to_int(block.get("number")),
            hash=self.read_text(block.get("hash")),
            timestamp=self.hex_to_int(block.get("timestamp")),
            base_fee_per_gas=self.hex_to_int(base_fee) if base_fee is not None else 0,
        )

    def parse_log_entry(self, value: object) -> LogEntry:
        entry = self.read_object(value)
        return LogEntry(
            address=self.parse_address(entry.get("address")),
            topics=[self.read_text(topic).lower() for topic in self.read_list(entry.get("topics"))],
            data=self.read_text(entry.get("data")),
            block_number=self.hex_to_int(entry.get("blockNumber")),
            block_hash=self.read_text(entry.get("blockHash")),
            transaction_hash=self.read_text(entry.get("transactionHash")),
            transaction_index=self.hex_to_int(entry.get("transactionIndex")),
            log_index=self.hex_to_int(entry.get("logIndex")),
        )

    def parse_receipt(self, value: object) -> TransactionReceipt:
        receipt = self.read_object(value)
        return TransactionReceipt(
            transaction_hash=self.read_text(receipt.get("transactionHash")),
            succeeded=self.hex_to_int(receipt.get("status")) == 1,
            block_number=self.hex_to_int(receipt.get("blockNumber")),
            block_hash=self.read_text(receipt.get("blockHash")),
            transaction_index=self.hex_to_int(receipt.get("transactionIndex")),
            gas_used=self.hex_to_int(receipt.get("gasUsed")),
            effective_gas_price=self.hex_to_int(receipt.get("effectiveGasPrice")),
            logs=[self.parse_log_entry(entry) for entry in self.read_list(receipt.get("logs"))],
        )

    def parse_block_transactions(self, value: object) -> BlockTransactions:
        head = self.parse_block_head(value)
        transfers: list[NativeTransfer] = []
        for transaction_value in self.read_list(self.read_object(value).get("transactions")):
            transaction = self.read_object(transaction_value)
            if (amount := self.hex_to_int(transaction.get("value"))) == 0:
                continue
            recipient = transaction.get("to")
            transfers.append(
                NativeTransfer(
                    transaction_hash=self.read_text(transaction.get("hash")),
                    sender=self.parse_address(transaction.get("from")),
                    recipient=self.parse_address(recipient) if recipient is not None else None,
                    value=amount,
                    block_number=head.number,
                    block_hash=head.hash,
                    transaction_index=self.hex_to_int(transaction.get("transactionIndex")),
                )
            )
        return BlockTransactions(head=head, transfers=transfers)

    def parse_mined_transaction(self, value: object) -> MinedTransaction:
        """``eth_getTransactionByHash`` of a mined transaction; its value may be 0."""
        transaction = self.read_object(value)
        recipient = transaction.get("to")
        return MinedTransaction(
            transaction_hash=self.read_text(transaction.get("hash")),
            sender=self.parse_address(transaction.get("from")),
            recipient=self.parse_address(recipient) if recipient is not None else None,
            value=self.hex_to_int(transaction.get("value")),
            block_number=self.hex_to_int(transaction.get("blockNumber")),
            block_hash=self.read_text(transaction.get("blockHash")),
            transaction_index=self.hex_to_int(transaction.get("transactionIndex")),
            nonce=self.hex_to_int(transaction.get("nonce")),
        )
