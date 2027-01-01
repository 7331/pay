"""Multicall3 calls this package's callers batch into one ``aggregate3``, and the integers they return."""

from eth_abi import encode
from eth_utils import function_signature_to_4byte_selector, keccak, to_checksum_address
import httpx2

from app.infrastructure.evm_rpc_api.models import Multicall3Call, Multicall3Result

# Deployed at this address on Polygon (checked 2026-10-09); a fork of Polygon has it.
# constant: the address the contract is deployed at, called by the endpoint and by the calls below
MULTICALL3_ADDRESS = to_checksum_address("0xcA11bde05977b3631167028862bE2a173976CA11")
# constant: the hash ERC-20 fixes for its Transfer event, compared with every log in four modules
TRANSFER_TOPIC = "0x" + keccak(text="Transfer(address,address,uint256)").hex()


def encode_balance_call(holder_address: str, *, token_address: str | None) -> Multicall3Call:
    """The holder's balance in one asset; no token address means the native coin."""
    if token_address is None:
        return encode_native_balance_call(holder_address)
    return encode_token_balance_call(token_address, holder_address=holder_address)


def encode_native_balance_call(holder_address: str) -> Multicall3Call:
    """Multicall3's own ``getEthBalance(holder)``, so native balances ride in the same aggregate3."""
    return Multicall3Call(
        target=MULTICALL3_ADDRESS,
        call_data=function_signature_to_4byte_selector("getEthBalance(address)")
        + encode(["address"], [holder_address]),
    )


def encode_block_number_call() -> Multicall3Call:
    """Multicall3's own ``getBlockNumber()``: the block an ``aggregate3`` at ``latest`` was read at."""
    return Multicall3Call(target=MULTICALL3_ADDRESS, call_data=function_signature_to_4byte_selector("getBlockNumber()"))


def encode_token_balance_call(token_address: str, *, holder_address: str) -> Multicall3Call:
    return Multicall3Call(
        target=token_address,
        call_data=function_signature_to_4byte_selector("balanceOf(address)") + encode(["address"], [holder_address]),
    )


def decode_uint256_result(result: Multicall3Result) -> int | None:
    """The uint256 a call returned; None when that call failed."""
    return decode_uint256(result.return_data) if result.succeeded else None


def decode_uint256(return_data: bytes) -> int:
    if len(return_data) < 32:
        raise httpx2.RemoteProtocolError("a uint256 return is shorter than 32 bytes")
    return int.from_bytes(return_data[:32], "big")
