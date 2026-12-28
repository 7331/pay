"""Builds and signs the transaction of each outgoing operation. The signature on a top-up another key
sends does not say who may send it, so a replacement always resends the first call, because a new signature could pay
the key twice. A treasury return goes only to the configured Safe, with the amount fixed when it was made."""

from eth_abi import encode
from eth_account.signers.local import LocalAccount
from eth_account.typed_transactions import TypedTransaction
from eth_typing import Hash32, HexStr
from eth_utils import function_signature_to_4byte_selector, to_checksum_address
from hexbytes import HexBytes

from app.infrastructure.deposit_factory_api.client import DepositFactoryAPIClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.infrastructure.safe_api.client import SafeAPIClient
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.enums import OperationFailureReason, OperationKind, OperatorKeyStatus
from app.payments.settlements.models import SettlementPassReadings, TransactionCall
from app.payments.settlements.operator_keys import OperatorKeyRing
from app.payments.settlements.pass_readings import SettlementPassReader
from app.payments.settlements.tables import OutgoingAttempt, OutgoingOperation

TRANSFER_SELECTOR = function_signature_to_4byte_selector("transfer(address,uint256)")


class OperationTransactionBuilder:
    def __init__(
        self,
        *,
        factory_clients: dict[str, DepositFactoryAPIClient],
        operator_key_rings: dict[str, OperatorKeyRing],
    ) -> None:
        self.factory_clients = factory_clients
        # A top-up sent for another key signs with that key's account, the module's delegate.
        self.operator_key_rings = operator_key_rings
        self.multicall3_codec = Multicall3Codec()
        self.safe_api_client = SafeAPIClient()
        self.pass_reader = SettlementPassReader()

    async def read_held_token_addresses(
        self, operation: OutgoingOperation, *, chain: EVMChainConfiguration, endpoint: EVMRPCEndpoint
    ) -> list[str]:
        """The tokens a sweep lists: those its deposit holds, without the ones the owner skipped (``--skip-token``). One
        token that cannot move reverts the whole sweep, so an unrelated or empty one is never listed. A token whose
        balance cannot be read counts as held."""
        listable_token_addresses = [
            token_address
            for token_address in ChainFactsService().list_token_addresses(chain)
            if token_address not in operation.skipped_token_addresses
        ]
        if operation.deposit_address is None or not listable_token_addresses:
            return listable_token_addresses
        results = await endpoint.aggregate3(
            [
                self.multicall3_codec.encode_token_balance_call(token_address, holder_address=operation.deposit_address)
                for token_address in listable_token_addresses
            ],
            block_hash=None,
        )
        return [
            token_address
            for token_address, result in zip(listable_token_addresses, results, strict=True)
            if (balance := self.multicall3_codec.decode_uint256_result(result)) is None or balance > 0
        ]

    async def build_transaction_call(
        self, operation: OutgoingOperation, *, chain: EVMChainConfiguration, endpoint: EVMRPCEndpoint
    ) -> TransactionCall | None:
        """None for a key operation whose treasury is no longer the configured one."""
        match operation.kind:
            case OperationKind.SWEEP | OperationKind.STATIC_DEPOSIT_SWEEP:
                if operation.invoice_salt is None or operation.destination_address is None:
                    raise ValueError(f"sweep {operation.id} lacks its salt or destination")
                call_data = self.factory_clients[chain.key].encode_sweep_call(
                    invoice_salt=operation.invoice_salt,
                    destination_address=operation.destination_address,
                    token_addresses=await self.read_held_token_addresses(operation, chain=chain, endpoint=endpoint),
                )
                return TransactionCall(
                    target_address=self.factory_clients[chain.key].factory_address, call_data=call_data, value=0
                )
            case OperationKind.REFUND:
                return self.build_transfer(operation)
            case OperationKind.TOP_UP:
                return await self.build_top_up_call(operation, chain=chain, endpoint=endpoint)
            case OperationKind.TREASURY_RETURN:
                if (
                    chain.treasury.treasury_safe_address is None
                    or operation.recipient_address != chain.treasury.treasury_safe_address
                ):
                    return None
                return self.build_transfer(operation)
            case OperationKind.TREASURY_SAFE_CREATION:
                if operation.destination_address is None:
                    raise ValueError(f"treasury Safe creation {operation.id} lacks its owner")
                call_data = self.build_treasury_safe_creation_call_data(
                    chain, owner_address=operation.destination_address, salt_nonce=self.read_salt_nonce(operation)
                )
                return TransactionCall(
                    target_address=chain.treasury.safe_proxy_factory_address, call_data=call_data, value=0
                )

    async def build_top_up_call(
        self, operation: OutgoingOperation, *, chain: EVMChainConfiguration, endpoint: EVMRPCEndpoint
    ) -> TransactionCall | None:
        """The top-up's ``executeAllowanceTransfer``: no signature when the key tops itself up,
        else its delegate signature at the allowance nonce read now. None when its treasury Safe or the key it tops up
        is not configured."""
        treasury = chain.treasury
        delegate_account = (
            self.operator_key_rings[chain.key].accounts_by_address.get(operation.recipient_address)
            if operation.recipient_address is not None
            else None
        )
        if (
            treasury.allowance_module_address is None
            or treasury.treasury_safe_address is None
            or operation.destination_address != treasury.treasury_safe_address
            or delegate_account is None
            or operation.amount_base_units is None
        ):
            return None
        delegate_signature = b""
        if delegate_account.address != operation.operator_address:
            (allowance_result,) = await endpoint.aggregate3(
                [
                    self.safe_api_client.encode_get_token_allowance_call(
                        allowance_module_address=treasury.allowance_module_address,
                        safe_address=treasury.treasury_safe_address,
                        delegate_address=delegate_account.address,
                        token_address=operation.token_address,
                    )
                ],
                block_hash=None,
            )
            if (allowance := self.safe_api_client.decode_token_allowance(allowance_result)) is None:
                # The step fails alone and runs next pass.
                raise RuntimeError(f"top-up {operation.id}: the delegate's allowance nonce is unreadable")
            transfer_hash = self.safe_api_client.hash_allowance_transfer(
                chain_id=chain.chain_id,
                allowance_module_address=treasury.allowance_module_address,
                safe_address=treasury.treasury_safe_address,
                token_address=operation.token_address,
                to_address=delegate_account.address,
                amount_base_units=operation.amount_base_units,
                allowance_nonce=allowance.nonce,
            )
            delegate_signature = bytes(delegate_account.unsafe_sign_hash(Hash32(transfer_hash)).signature)
        call_data = self.safe_api_client.encode_execute_allowance_transfer_to_delegate(
            safe_address=treasury.treasury_safe_address,
            token_address=operation.token_address,
            delegate_address=delegate_account.address,
            amount_base_units=operation.amount_base_units,
            delegate_signature=delegate_signature,
        )
        return TransactionCall(target_address=treasury.allowance_module_address, call_data=call_data, value=0)

    def read_salt_nonce(self, operation: OutgoingOperation) -> int:
        """A Safe creation keeps its ``saltNonce`` in the 32-byte ``invoice_salt`` column."""
        if operation.invoice_salt is None:
            raise ValueError(f"treasury Safe creation {operation.id} lacks its salt nonce")
        return int.from_bytes(operation.invoice_salt, "big")

    def build_treasury_safe_creation_call_data(
        self, chain: EVMChainConfiguration, *, owner_address: str, salt_nonce: int
    ) -> bytes:
        return self.safe_api_client.encode_create_proxy_with_nonce(
            singleton_address=chain.treasury.safe_singleton_address,
            initializer=self.safe_api_client.encode_safe_setup_initializer(
                owner_address=owner_address, fallback_handler_address=chain.treasury.safe_fallback_handler_address
            ),
            salt_nonce=salt_nonce,
        )

    def build_transfer(self, operation: OutgoingOperation) -> TransactionCall:
        """A native value transfer or a token ``transfer`` of the operation's amount to its recipient."""
        if operation.recipient_address is None or operation.amount_base_units is None:
            raise ValueError(f"{operation.kind.value} {operation.id} lacks its recipient or amount")
        if operation.token_address is None:
            return TransactionCall(
                target_address=operation.recipient_address, call_data=b"", value=operation.amount_base_units
            )
        call_data = TRANSFER_SELECTOR + encode(
            ["address", "uint256"], [operation.recipient_address, operation.amount_base_units]
        )
        return TransactionCall(target_address=operation.token_address, call_data=call_data, value=0)

    def get_nonce(self, operation: OutgoingOperation) -> int:
        """An operation has its nonce from its first signature on."""
        if operation.nonce is None:
            raise ValueError(f"{operation.kind.value} {operation.id} lacks its nonce")
        return operation.nonce

    def sign_attempt(
        self,
        operation: OutgoingOperation,
        *,
        account: LocalAccount,
        chain: EVMChainConfiguration,
        transaction_call: TransactionCall,
        gas_limit: int,
        max_fee_per_gas: int,
        max_priority_fee_per_gas: int,
    ) -> OutgoingAttempt:
        """An EIP-1559 transaction at the operation's nonce, as the attempt row stored before it is sent."""
        signed = account.sign_transaction(
            {
                "type": 2,
                "chainId": chain.chain_id,
                "nonce": self.get_nonce(operation),
                "to": HexStr(transaction_call.target_address),
                "value": transaction_call.value,
                "data": transaction_call.call_data,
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

    def read_stored_call(self, attempt: OutgoingAttempt) -> TransactionCall:
        """The call a stored attempt was signed with."""
        transaction = TypedTransaction.from_bytes(HexBytes(attempt.raw_transaction)).as_dict()
        return TransactionCall(
            target_address=to_checksum_address(transaction["to"]),
            call_data=bytes(transaction["data"]),
            value=int(transaction["value"]),
        )

    def find_key_operation_failure_reason(
        self, operation: OutgoingOperation, *, ring: OperatorKeyRing, readings: SettlementPassReadings
    ) -> OperationFailureReason | None:
        """Why the key of a top-up or treasury return cannot sign it (it then fails before any nonce is spent); None
        when it can."""
        status = self.pass_reader.get_key_status(readings, address=operation.operator_address)
        if operation.operator_address not in ring.accounts_by_address or status == OperatorKeyStatus.FROZEN:
            return OperationFailureReason.OPERATOR_KEY_UNUSABLE
        if operation.kind != OperationKind.TOP_UP:
            return None
        if status != OperatorKeyStatus.ACTIVE:
            # A retired key takes in nothing more: what it holds is going back to the treasury.
            return OperationFailureReason.OPERATOR_KEY_RETIRED
        recipient_address = operation.recipient_address
        if recipient_address != operation.operator_address and (
            recipient_address is None
            or recipient_address not in ring.accounts_by_address
            or self.pass_reader.get_key_status(readings, address=recipient_address) != OperatorKeyStatus.ACTIVE
        ):
            # Sent for another key (operator_key_maintenance_service.py): that key must be active too, so no allowance
            # flows into a frozen or retired one.
            return OperationFailureReason.TOP_UP_RECIPIENT_UNUSABLE
        return None
