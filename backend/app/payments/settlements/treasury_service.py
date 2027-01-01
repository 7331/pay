"""Makes and sets up the treasury Safe that tops up the operator keys. Its owner can never be an
operator key, since a key on the server must not own the money it is topped up from. The owner sends
the setup calls in the Safe app, so its key never comes here."""

from eth_utils import keccak, to_checksum_address

from app.infrastructure.evm_rpc_api import multicall3_codec
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import Multicall3Result
from app.infrastructure.postgres.client import SessionFactory
from app.infrastructure.safe_api.client import (
    build_add_delegate_call,
    build_enable_module_call,
    build_remove_delegate_call,
    build_set_allowance_call,
    decode_bool,
    decode_delegate_slot,
    decode_owners,
    decode_token_allowance,
    encode_delegate_slot_call,
    encode_get_owners_call,
    encode_get_threshold_call,
    encode_get_token_allowance_call,
    encode_is_module_enabled_call,
    encode_safe_setup_initializer,
    predict_safe_proxy_address,
)
from app.infrastructure.safe_api.configuration import DAILY_RESET_MINUTES
from app.infrastructure.safe_api.models import SafeCall
from app.payments.chains.chain_facts_service import list_top_up_rules
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import EVMChainConfiguration
from app.payments.chains.service import convert_to_base_units
from app.payments.settlements.enums import (
    ACTIVE_STATUSES,
    OperationKind,
    OperationStatus,
    OperatorKeyStatus,
    TreasurySafeCreationState,
)
from app.payments.settlements.models import OperatorKeyReport, TreasurySafeCreation, TreasuryStatus
from app.payments.settlements.operator_key_maintenance_service import OperatorKeyMaintenanceService
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.tables import OutgoingOperation

# Keeps the project's first name for good: another text here makes another Safe address.
SALT_NONCE_DOMAIN = b"pay-7331 treasury"


class TreasuryService:
    def __init__(
        self,
        *,
        chain: EVMChainConfiguration,
        key_addresses: dict[str, OperatorKeyRole],
        rpc_client: EVMRPCClient,
        session_factory: SessionFactory,
    ) -> None:
        self.chain = chain
        self.key_addresses = key_addresses
        self.rpc_client = rpc_client
        self.session_factory = session_factory

    def configured_safe_and_module(self) -> tuple[str, str]:
        treasury = self.chain.treasury
        if treasury.treasury_safe_address is None or treasury.allowance_module_address is None:
            raise ValueError(
                f"no treasury Safe or Allowance Module for {self.chain.key} "
                f"(PAY_TREASURY_SAFE_ADDRESS_{self.chain.key.upper()}, chains.toml)"
            )
        return treasury.treasury_safe_address, treasury.allowance_module_address

    async def raise_if_owner_is_operator_key(self, owner_address: str) -> None:
        async with self.session_factory() as session:
            key_states = await SettlementRepository(session=session).list_operator_key_states(self.chain.key)
        operator_addresses = {
            *self.key_addresses,
            *(state.operator_address for state in key_states),
        }
        if to_checksum_address(owner_address) in operator_addresses:
            raise ValueError(
                "that address is an operator key: the treasury Safe's owner must be the owner's own wallet"
            )

    # create-safe

    def compute_salt_nonce(self, owner_address: str) -> int:
        """Deterministic per chain and owner, so ``create-safe`` finds its own Safe again."""
        return int.from_bytes(
            keccak(
                SALT_NONCE_DOMAIN
                + self.chain.chain_id.to_bytes(32, "big")
                + bytes.fromhex(to_checksum_address(owner_address).removeprefix("0x"))
            ),
            "big",
        )

    async def create_safe(self, *, owner_address: str) -> TreasurySafeCreation:
        chain = self.chain
        owner_address = to_checksum_address(owner_address)
        await self.raise_if_owner_is_operator_key(owner_address)
        salt_nonce = self.compute_salt_nonce(owner_address)

        async def predict(endpoint: EVMRPCEndpoint) -> tuple[str, bool]:
            safe_address = await predict_safe_proxy_address(
                endpoint,
                proxy_factory_address=chain.treasury.safe_proxy_factory_address,
                singleton_address=chain.treasury.safe_singleton_address,
                initializer=encode_safe_setup_initializer(
                    owner_address=owner_address,
                    fallback_handler_address=chain.treasury.safe_fallback_handler_address,
                ),
                salt_nonce=salt_nonce,
            )
            return safe_address, bool(await endpoint.read_addresses_with_code([safe_address]))

        safe_address, deployed = await self.rpc_client.call_with_failover(predict)
        if deployed:
            return TreasurySafeCreation(
                safe_address=safe_address, state=TreasurySafeCreationState.DEPLOYED, operation_id=None
            )
        async with self.session_factory() as session, session.begin():
            repository = SettlementRepository(session=session)
            for operation in await repository.list_key_operations(chain.key, statuses=ACTIVE_STATUSES):
                if operation.kind == OperationKind.TREASURY_SAFE_CREATION and operation.recipient_address == (
                    safe_address
                ):
                    return TreasurySafeCreation(
                        safe_address=safe_address, state=TreasurySafeCreationState.UNDER_WAY, operation_id=operation.id
                    )
            operation = await repository.insert_operation(
                OutgoingOperation(
                    kind=OperationKind.TREASURY_SAFE_CREATION,
                    status=OperationStatus.PENDING,
                    invoice_id=None,
                    chain_key=chain.key,
                    operator_address=next(
                        address for address, role in self.key_addresses.items() if role == OperatorKeyRole.REFUND
                    ),
                    destination_address=owner_address,
                    recipient_address=safe_address,
                    invoice_salt=salt_nonce.to_bytes(32, "big"),
                )
            )
            return TreasurySafeCreation(
                safe_address=safe_address, state=TreasurySafeCreationState.RECORDED, operation_id=operation.id
            )

    # setup-transactions

    async def build_setup_calls(self) -> list[SafeCall]:
        """What the Safe still has to do so the keys can pull their top-ups, read at ``latest``."""
        chain = self.chain
        safe_address, module_address = self.configured_safe_and_module()
        async with self.session_factory() as session:
            key_states = await SettlementRepository(session=session).list_operator_key_states(chain.key)
        status_by_address = {state.operator_address: state.status for state in key_states}
        active_addresses = [
            address
            for address in self.key_addresses
            if status_by_address.get(address, OperatorKeyStatus.ACTIVE) == OperatorKeyStatus.ACTIVE
        ]
        removed_addresses = [
            state.operator_address
            for state in key_states
            if state.status != OperatorKeyStatus.ACTIVE or state.operator_address not in self.key_addresses
        ]
        assets_by_symbol = {asset.symbol: asset for asset in chain.assets}
        wanted_allowances = [
            (
                address,
                (asset := assets_by_symbol[rule.asset_symbol]),
                convert_to_base_units(asset, amount=rule.daily_allowance_amount),
            )
            for address in active_addresses
            for rule in list_top_up_rules(chain, role=self.key_addresses[address])
        ]
        delegate_addresses = [*active_addresses, *removed_addresses]

        async def read(endpoint: EVMRPCEndpoint) -> list[Multicall3Result]:
            return await endpoint.aggregate3(
                [
                    encode_is_module_enabled_call(safe_address=safe_address, module_address=module_address),
                    *(
                        encode_delegate_slot_call(
                            allowance_module_address=module_address,
                            safe_address=safe_address,
                            delegate_address=address,
                        )
                        for address in delegate_addresses
                    ),
                    *(
                        encode_get_token_allowance_call(
                            allowance_module_address=module_address,
                            safe_address=safe_address,
                            delegate_address=address,
                            token_address=asset.token_address,
                        )
                        for address, asset, _ in wanted_allowances
                    ),
                ],
                block_hash=None,
            )

        results = await self.rpc_client.call_with_failover(read)
        module_enabled = decode_bool(results[0])
        delegate_slots = {
            address: decode_delegate_slot(result)
            for address, result in zip(delegate_addresses, results[1 : 1 + len(delegate_addresses)], strict=True)
        }
        allowance_results = results[1 + len(delegate_addresses) :]
        calls: list[SafeCall] = []
        if module_enabled is not True:
            calls.append(build_enable_module_call(safe_address=safe_address, module_address=module_address))
        calls.extend(
            build_add_delegate_call(allowance_module_address=module_address, delegate_address=address)
            for address in active_addresses
            if delegate_slots.get(address) != address
        )
        for (address, asset, allowance_base_units), result in zip(wanted_allowances, allowance_results, strict=True):
            allowance = decode_token_allowance(result)
            if (
                allowance is None
                or allowance.amount != allowance_base_units
                or allowance.reset_time_minutes != DAILY_RESET_MINUTES
            ):
                calls.append(
                    build_set_allowance_call(
                        allowance_module_address=module_address,
                        delegate_address=address,
                        token_address=asset.token_address,
                        allowance_base_units=allowance_base_units,
                    )
                )
        calls.extend(
            build_remove_delegate_call(allowance_module_address=module_address, delegate_address=address)
            for address in removed_addresses
            if delegate_slots.get(address) == address
        )
        return calls

    # status

    async def read_status(self) -> TreasuryStatus:
        safe_address, module_address = self.configured_safe_and_module()

        async def read(endpoint: EVMRPCEndpoint) -> tuple[list[Multicall3Result], OperatorKeyReport]:
            results = await endpoint.aggregate3(
                [
                    encode_get_owners_call(safe_address),
                    encode_get_threshold_call(safe_address),
                    encode_is_module_enabled_call(safe_address=safe_address, module_address=module_address),
                    *(
                        encode_delegate_slot_call(
                            allowance_module_address=module_address,
                            safe_address=safe_address,
                            delegate_address=address,
                        )
                        for address in self.key_addresses
                    ),
                ],
                block_hash=None,
            )
            key_report = await OperatorKeyMaintenanceService(
                chain=self.chain,
                key_addresses=self.key_addresses,
                session_factory=self.session_factory,
                rpc_client=self.rpc_client,
            ).build_report(endpoint, block_heads=await endpoint.read_block_heads())
            return results, key_report

        results, key_report = await self.rpc_client.call_with_failover(read)
        return TreasuryStatus(
            safe_address=safe_address,
            owners=decode_owners(results[0]),
            threshold=multicall3_codec.decode_uint256_result(results[1]),
            module_enabled=decode_bool(results[2]),
            delegates={
                address: None if (slot := decode_delegate_slot(result)) is None else slot == address
                for address, result in zip(self.key_addresses, results[3:], strict=True)
            },
            pending_setup_calls=[call.description for call in await self.build_setup_calls()],
            key_report=key_report,
        )
