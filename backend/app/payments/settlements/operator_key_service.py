"""Tracks each operator key as active, frozen or retired. A key whose nonce on chain is past what
we handed out was used somewhere else, so it is frozen and never signs again until the owner unfreezes it. What a key
did before we first saw it is not a leak, so a new key starts at its current nonce."""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.chains.enums import OperatorKeyRole
from app.payments.settlements.enums import OperatorKeyStatus
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_keys import OperatorKeyAddresses, OperatorKeyStateValue
from app.payments.settlements.repository import SettlementRepository
from app.payments.settlements.tables import OperatorKeyState, OperatorNonce

logger = structlog.get_logger(__name__)

NEW_KEY_REASON = "configured key first seen"


class OperatorKeyService:
    def __init__(self, session: AsyncSession) -> None:
        self.repository = SettlementRepository(session=session)
        self.operator_key_facts_service = OperatorKeyFactsService()

    def build_key_state_value(self, key_state: OperatorKeyState) -> OperatorKeyStateValue:
        return OperatorKeyStateValue(
            key_id=key_state.id,
            chain_key=key_state.chain_key,
            operator_address=key_state.operator_address,
            role=key_state.role,
            status=key_state.status,
            reason=key_state.reason,
            changed_at=key_state.changed_at,
        )

    async def ensure_key_states(
        self, chain_key: str, *, addresses: OperatorKeyAddresses, latest_nonce_by_address: dict[str, int]
    ) -> list[OperatorKeyStateValue]:
        """Adds a row for every configured key, starting a new one at its ``latest`` nonce, and returns every key of the
        chain, configured or not. A configured key's role follows the configuration."""
        now = datetime.now(UTC)
        for address in self.operator_key_facts_service.list_all_addresses(addresses):
            role = self.operator_key_facts_service.find_role(addresses, address=address) or OperatorKeyRole.SWEEPER
            state_inserted = await self.repository.insert_operator_key_state_if_missing(
                OperatorKeyState(
                    chain_key=chain_key,
                    operator_address=address,
                    role=role,
                    status=OperatorKeyStatus.ACTIVE,
                    reason=NEW_KEY_REASON,
                    changed_at=now,
                )
            )
            latest_nonce = latest_nonce_by_address.get(address)
            if latest_nonce is None:
                continue
            await self.repository.insert_operator_nonce_if_missing(
                chain_key, operator_address=address, next_nonce=latest_nonce
            )
            if state_inserted:
                await self.repository.raise_operator_next_nonce(
                    chain_key, operator_address=address, minimum_next_nonce=latest_nonce
                )
        key_states = await self.repository.list_operator_key_states(chain_key)
        for key_state in key_states:
            role = self.operator_key_facts_service.find_role(addresses, address=key_state.operator_address)
            if role is not None and key_state.role != role:
                key_state.role = role
        await self.repository.session.flush()
        return [self.build_key_state_value(key_state) for key_state in key_states]

    async def list_key_states(self, chain_key: str | None = None) -> list[OperatorKeyStateValue]:
        return [
            self.build_key_state_value(key_state)
            for key_state in await self.repository.list_operator_key_states(chain_key)
        ]

    async def find_unusable_addresses(self, chain_key: str) -> set[str]:
        """Frozen and retired keys: no new work and, frozen, no signature at all."""
        return {
            key_state.operator_address
            for key_state in await self.repository.list_operator_key_states(chain_key)
            if key_state.status != OperatorKeyStatus.ACTIVE
        }

    async def choose_sweep_key_address(self, chain_key: str, *, addresses: OperatorKeyAddresses) -> str | None:
        return self.operator_key_facts_service.choose_sweep_key_address(
            addresses,
            unusable_addresses=await self.find_unusable_addresses(chain_key),
            active_operation_counts=await self.repository.count_active_operations_by_operator(chain_key),
        )

    async def freeze_key(self, chain_key: str, *, operator_address: str, role: OperatorKeyRole, reason: str) -> bool:
        """``frozen`` (a row is made if the key has none yet); True when this call froze it."""
        key_state = await self.repository.find_operator_key_state(
            chain_key, operator_address=operator_address, lock=True
        )
        if key_state is None:
            await self.repository.insert_operator_key_state_if_missing(
                OperatorKeyState(
                    chain_key=chain_key,
                    operator_address=operator_address,
                    role=role,
                    status=OperatorKeyStatus.ACTIVE,
                    reason=NEW_KEY_REASON,
                    changed_at=datetime.now(UTC),
                )
            )
            key_state = await self.repository.find_operator_key_state(
                chain_key, operator_address=operator_address, lock=True
            )
        if key_state is None or key_state.status == OperatorKeyStatus.FROZEN:
            return False
        await self.change_status(key_state, status=OperatorKeyStatus.FROZEN, reason=reason)
        return True

    async def lock_if_frozen(self, chain_key: str, *, operator_address: str) -> bool:
        """True when the key is frozen; it then stays so until this transaction ends."""
        key_state = await self.repository.find_operator_key_state(
            chain_key, operator_address=operator_address, lock=True
        )
        return key_state is not None and key_state.status == OperatorKeyStatus.FROZEN

    async def find_abandoned_nonces(
        self, chain_key: str, *, operator_address: str, latest_transaction_count: int
    ) -> list[int]:
        """Nonces the key was given but never used, which hold up every later one. ``latest_transaction_count`` must be
        read before this, so a nonce handed out between the two reads is in the rows read."""
        next_nonces = await self.repository.read_next_nonces(chain_key, operator_addresses=[operator_address])
        held_nonces = await self.repository.list_active_operation_nonces(chain_key, operator_address=operator_address)
        return [
            nonce
            for nonce in range(latest_transaction_count, next_nonces.get(operator_address, 0))
            if nonce not in held_nonces
        ]

    async def raise_if_nonces_are_abandoned(
        self, chain_key: str, *, operator_address: str, latest_transaction_count: int
    ) -> None:
        """A key may sign again (unfrozen, or retired for its returns) only with no nonce gap before its next one."""
        abandoned_nonces = await self.find_abandoned_nonces(
            chain_key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
        )
        if not abandoned_nonces:
            return
        raise ValueError(
            f"nonces {', '.join(str(nonce) for nonce in abandoned_nonces)} of {operator_address} were handed out but "
            "never used (its sweeps or top-ups ended while it was frozen); every later transaction would wait behind "
            f"them. Fill them first: `operator fill-abandoned-nonces --chain {chain_key} --address "
            f"{operator_address}`, then run this again"
        )

    async def retire_key(
        self, chain_key: str, *, operator_address: str, latest_transaction_count: int
    ) -> OperatorKeyStateValue:
        key_state = await self.lock_key_state(chain_key, operator_address=operator_address)
        if key_state.status == OperatorKeyStatus.RETIRED:
            raise ValueError("that key is already retired")
        await self.raise_if_nonces_are_abandoned(
            chain_key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
        )
        await self.change_status(key_state, status=OperatorKeyStatus.RETIRED, reason="retired by the owner")
        return self.build_key_state_value(key_state)

    async def unfreeze_key(
        self,
        chain_key: str,
        *,
        operator_address: str,
        reason: str,
        latest_transaction_count: int,
        pending_transaction_count: int,
    ) -> OperatorKeyStateValue:
        """``active`` again, its allocator row moved up to the chain's pending count (the nonces used elsewhere). The
        nonces are checked with the key's row locked, so the watcher gives none up in between."""
        key_state = await self.lock_key_state(chain_key, operator_address=operator_address)
        if key_state.status != OperatorKeyStatus.FROZEN:
            raise ValueError(f"that key is {key_state.status.value}, not frozen")
        await self.raise_if_nonces_are_abandoned(
            chain_key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
        )
        nonce_row = await self.repository.lock_operator_nonce(chain_key, operator_address=operator_address)
        if nonce_row is None:
            await self.repository.insert_operator_nonce(
                OperatorNonce(
                    chain_key=chain_key, operator_address=operator_address, next_nonce=pending_transaction_count
                )
            )
        else:
            nonce_row.next_nonce = max(nonce_row.next_nonce, pending_transaction_count)
        await self.change_status(key_state, status=OperatorKeyStatus.ACTIVE, reason=f"unfrozen by the owner: {reason}")
        return self.build_key_state_value(key_state)

    async def lock_key_state(self, chain_key: str, *, operator_address: str) -> OperatorKeyState:
        key_state = await self.repository.find_operator_key_state(
            chain_key, operator_address=operator_address, lock=True
        )
        if key_state is None:
            raise ValueError(f"no operator key {operator_address} on {chain_key}")
        return key_state

    async def change_status(self, key_state: OperatorKeyState, *, status: OperatorKeyStatus, reason: str) -> None:
        previous_status = key_state.status
        key_state.status = status
        key_state.reason = reason[:200]
        key_state.changed_at = datetime.now(UTC)
        await self.repository.session.flush()
        logger.warning(
            "An operator key changed status",
            chain_key=key_state.chain_key,
            key_id=key_state.id,
            operator_address=key_state.operator_address,
            previous_status=previous_status.value,
            status=status.value,
            reason=key_state.reason,
        )
