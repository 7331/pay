from eth_account.signers.local import LocalAccount
from eth_account.typed_transactions import TypedTransaction
from eth_typing import HexStr
from eth_utils import to_checksum_address
from hexbytes import HexBytes

from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.tables import OutgoingAttempt, OutgoingOperation


class OperationAttemptSigner:
    """Signs an operation's transaction into the attempt row stored before it is sent, and reads back what a stored
    attempt was signed with."""

    def sign_attempt(
        self,
        operation: OutgoingOperation,
        *,
        account: LocalAccount,
        chain: EVMChainConfiguration,
        nonce: int,
        target_address: str,
        call_data: bytes,
        value: int,
        gas_limit: int,
        max_fee_per_gas: int,
        max_priority_fee_per_gas: int,
    ) -> OutgoingAttempt:
        """An EIP-1559 transaction signed by the operation's key, as the attempt row stored before it is sent."""
        signed = account.sign_transaction(
            {
                "type": 2,
                "chainId": chain.chain_id,
                "nonce": nonce,
                "to": HexStr(target_address),
                "value": value,
                "data": call_data,
                "gas": gas_limit,
                "maxFeePerGas": max_fee_per_gas,
                "maxPriorityFeePerGas": max_priority_fee_per_gas,
            }
        )
        return OutgoingAttempt(
            operation_id=operation.id,
            raw_transaction=bytes(signed.raw_transaction),
            transaction_hash="0x" + bytes(signed.hash).hex(),
            gas_limit=gas_limit,
            max_fee_per_gas=max_fee_per_gas,
            max_priority_fee_per_gas=max_priority_fee_per_gas,
        )

    def read_stored_call(self, attempt: OutgoingAttempt) -> tuple[str, bytes, int]:
        """The target, call data and value a stored attempt was signed with (the EIP-1559 transaction
        ``sign_attempt`` signs)."""
        transaction = TypedTransaction.from_bytes(HexBytes(attempt.raw_transaction)).as_dict()
        return to_checksum_address(transaction["to"]), bytes(transaction["data"]), int(transaction["value"])
