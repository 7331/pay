"""JSON-RPC results read into ``models.py`` models: every value's JSON type checked, never converted."""

from collections.abc import Sequence

from eth_utils import to_checksum_address
import httpx2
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

# Strict: a JSON number is not text, and text is not a number.
# constant: an adapter built once for the two functions that read a text from every reply
TEXT_ADAPTER = TypeAdapter(str, config=ConfigDict(strict=True))
# constant: an adapter built once for the two functions that read an object from every reply
OBJECT_ADAPTER = TypeAdapter(dict[str, object], config=ConfigDict(strict=True))
# constant: an adapter built once for the two functions that read a list from a reply
LIST_ADAPTER = TypeAdapter(list[object], config=ConfigDict(strict=True))


def hex_to_int(value: object) -> int:
    try:
        text = TEXT_ADAPTER.validate_python(value)
    except ValidationError:
        raise httpx2.RemoteProtocolError(f"expected a hex quantity, got {type(value).__name__}") from None
    if not text.startswith("0x"):
        raise httpx2.RemoteProtocolError(f"expected a hex quantity, got {type(value).__name__}")
    try:
        return int(text, 16)
    except ValueError:
        raise httpx2.RemoteProtocolError(f"expected a hex quantity, got {text[:100]!r}") from None


def hex_to_bytes(value: object) -> bytes:
    text = read_text(value)
    try:
        return bytes.fromhex(text.removeprefix("0x"))
    except ValueError:
        raise httpx2.RemoteProtocolError(f"expected hex bytes, got {text[:100]!r}") from None


def parse_address(value: object) -> str:
    text = read_text(value)
    try:
        return to_checksum_address(text)
    except ValueError:
        raise httpx2.RemoteProtocolError(f"expected an address, got {text[:100]!r}") from None


def read_text(value: object) -> str:
    try:
        return TEXT_ADAPTER.validate_python(value)
    except ValidationError:
        raise httpx2.RemoteProtocolError(f"expected a string, got {type(value).__name__}") from None


def read_object(value: object) -> dict[str, object]:
    try:
        return OBJECT_ADAPTER.validate_python(value)
    except ValidationError:
        raise httpx2.RemoteProtocolError(f"expected an object, got {type(value).__name__}") from None


def read_list(value: object) -> list[object]:
    try:
        return LIST_ADAPTER.validate_python(value)
    except ValidationError:
        raise httpx2.RemoteProtocolError(f"expected a list, got {type(value).__name__}") from None


def find_error(reply: dict[str, object]) -> JSONRPCError | None:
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


def read_batch_replies(reply: object) -> list[dict[str, object]] | None:
    """A batch's replies as received. None when the reply is not a list: an endpoint answers a bad batch with one
    error object."""
    try:
        entries = LIST_ADAPTER.validate_python(reply)
    except ValidationError:
        return None
    return [read_object(entry) for entry in entries]


def match_batch_replies(
    replies: list[dict[str, object]], *, request_ids: Sequence[JsonValue]
) -> list[dict[str, object]] | None:
    """The replies in request order, matched by ``id``, since JSON-RPC 2.0 lets a server answer in any order
    (https://www.jsonrpc.org/specification#batch). None unless every request has exactly one reply: a result must
    never be read as another request's answer."""
    matched: list[dict[str, object]] = []
    for request_id in request_ids:
        if len(answers := [entry for entry in replies if entry.get("id") == request_id]) != 1:
            return None
        matched.extend(answers)
    return matched


def is_contract_code(code_hex: str) -> bool:
    """Non-empty code other than an EIP-7702 delegation designator, ``0xef0100`` then a 20-byte address
    (https://eips.ethereum.org/EIPS/eip-7702): that marks an externally owned account, not a contract."""
    if (code := code_hex.lower().removeprefix("0x")) in {"", "0"}:
        return False
    # EIP-7702 delegation designator: 0xef0100 || address, 23 bytes.
    return not (len(code) == 46 and code.startswith("ef0100"))


def build_block_head(block: dict[str, object]) -> BlockHead:
    return BlockHead(
        number=hex_to_int(block.get("number")),
        hash=read_text(block.get("hash")),
        timestamp=hex_to_int(block.get("timestamp")),
        base_fee_per_gas=hex_to_int(block.get("baseFeePerGas")),
    )


def parse_block_head(value: object) -> BlockHead:
    return build_block_head(read_object(value))


def parse_log_entry(value: object) -> LogEntry:
    entry = read_object(value)
    return LogEntry(
        address=parse_address(entry.get("address")),
        topics=[read_text(topic).lower() for topic in read_list(entry.get("topics"))],
        data=read_text(entry.get("data")),
        block_number=hex_to_int(entry.get("blockNumber")),
        block_hash=read_text(entry.get("blockHash")),
        transaction_hash=read_text(entry.get("transactionHash")),
        transaction_index=hex_to_int(entry.get("transactionIndex")),
        log_index=hex_to_int(entry.get("logIndex")),
    )


def parse_receipt(value: object) -> TransactionReceipt:
    receipt = read_object(value)
    return TransactionReceipt(
        transaction_hash=read_text(receipt.get("transactionHash")),
        succeeded=hex_to_int(receipt.get("status")) == 1,
        block_number=hex_to_int(receipt.get("blockNumber")),
        block_hash=read_text(receipt.get("blockHash")),
        transaction_index=hex_to_int(receipt.get("transactionIndex")),
        gas_used=hex_to_int(receipt.get("gasUsed")),
        effective_gas_price=hex_to_int(receipt.get("effectiveGasPrice")),
        logs=[parse_log_entry(entry) for entry in read_list(receipt.get("logs"))],
    )


def parse_block_transactions(value: object) -> BlockTransactions:
    block = read_object(value)
    head = build_block_head(block)
    transfers: list[NativeTransfer] = []
    for transaction_value in read_list(block.get("transactions")):
        transaction = read_object(transaction_value)
        if (amount := hex_to_int(transaction.get("value"))) == 0:
            continue
        recipient = transaction.get("to")
        transfers.append(
            NativeTransfer(
                transaction_hash=read_text(transaction.get("hash")),
                sender=parse_address(transaction.get("from")),
                recipient=parse_address(recipient) if recipient is not None else None,
                value=amount,
                block_number=head.number,
                block_hash=head.hash,
                transaction_index=hex_to_int(transaction.get("transactionIndex")),
            )
        )
    return BlockTransactions(head=head, transfers=transfers)


def parse_mined_transaction(value: object) -> MinedTransaction:
    """``eth_getTransactionByHash`` of a mined transaction; its value may be 0."""
    transaction = read_object(value)
    recipient = transaction.get("to")
    return MinedTransaction(
        transaction_hash=read_text(transaction.get("hash")),
        sender=parse_address(transaction.get("from")),
        recipient=parse_address(recipient) if recipient is not None else None,
        value=hex_to_int(transaction.get("value")),
        block_number=hex_to_int(transaction.get("blockNumber")),
        block_hash=read_text(transaction.get("blockHash")),
        transaction_index=hex_to_int(transaction.get("transactionIndex")),
        nonce=hex_to_int(transaction.get("nonce")),
    )
