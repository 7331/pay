"""Multicall3 calls this package's callers batch into one ``aggregate3``, and the integers they return."""

from eth_abi import encode
from eth_utils import function_signature_to_4byte_selector, to_checksum_address
import httpx

from app.infrastructure.evm_rpc_api.models import Multicall3Call, Multicall3Result

# Deployed at this address on Polygon and Amoy (checked 2026-10-09); a fork of Polygon has it.
MULTICALL3_ADDRESS = to_checksum_address("0xcA11bde05977b3631167028862bE2a173976CA11")
# Calls per aggregate3. 500 cold balance reads estimated 4.3M gas and 112 KB of call data on
# Polygon (2026-10-09): well under geth's default 50M eth_call gas cap and 5 MiB request body limit.
MULTICALL3_CHUNK_SIZE = 500
GET_ETH_BALANCE_SELECTOR = function_signature_to_4byte_selector("getEthBalance(address)")
GET_BLOCK_NUMBER_SELECTOR = function_signature_to_4byte_selector("getBlockNumber()")
BALANCE_OF_SELECTOR = function_signature_to_4byte_selector("balanceOf(address)")


class Multicall3Codec:
    """Encodes the balance and block number calls of an ``aggregate3`` and decodes a uint256 answer."""

    def encode_balance_call(self, holder_address: str, *, token_address: str | None) -> Multicall3Call:
        """The holder's balance in one asset; no token address means the native coin."""
        if token_address is None:
            return self.encode_native_balance_call(holder_address)
        return self.encode_token_balance_call(token_address, holder_address=holder_address)

    def encode_native_balance_call(self, holder_address: str) -> Multicall3Call:
        """Multicall3's own ``getEthBalance(holder)``, so native balances ride in the same aggregate3."""
        return Multicall3Call(
            target=MULTICALL3_ADDRESS, call_data=GET_ETH_BALANCE_SELECTOR + encode(["address"], [holder_address])
        )

    def encode_block_number_call(self) -> Multicall3Call:
        """Multicall3's own ``getBlockNumber()``: the block an ``aggregate3`` at ``latest`` was read at."""
        return Multicall3Call(target=MULTICALL3_ADDRESS, call_data=GET_BLOCK_NUMBER_SELECTOR)

    def encode_token_balance_call(self, token_address: str, *, holder_address: str) -> Multicall3Call:
        return Multicall3Call(
            target=token_address, call_data=BALANCE_OF_SELECTOR + encode(["address"], [holder_address])
        )

    def decode_uint256_result(self, result: Multicall3Result) -> int | None:
        """The uint256 a call returned; None when that call failed."""
        return self.decode_uint256(result.return_data) if result.succeeded else None

    def decode_uint256(self, return_data: bytes) -> int:
        if len(return_data) < 32:
            raise httpx.RemoteProtocolError("a uint256 return is shorter than 32 bytes")
        return int.from_bytes(return_data[:32], "big")
