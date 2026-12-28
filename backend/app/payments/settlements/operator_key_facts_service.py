from app.payments.chains.enums import OperatorKeyRole
from app.payments.settlements.enums import OperatorKeyStatus
from app.payments.settlements.models import OperatorKeyReadings
from app.payments.settlements.operator_keys import OperatorKeyAddresses


class OperatorKeyFactsService:
    """Answers what a chain's operator key addresses and one look's readings say about a key: its role, its status,
    whether it was used elsewhere, and which key a new sweep goes to."""

    def list_all_addresses(self, addresses: OperatorKeyAddresses) -> list[str]:
        return [addresses.refund_key_address, *addresses.sweeper_key_addresses]

    def list_sweep_candidate_addresses(self, addresses: OperatorKeyAddresses) -> list[str]:
        """The keys a sweep may be signed by: the sweepers, or the refund key when there are none."""
        return addresses.sweeper_key_addresses or [addresses.refund_key_address]

    def find_role(self, addresses: OperatorKeyAddresses, *, address: str) -> OperatorKeyRole | None:
        if address == addresses.refund_key_address:
            return OperatorKeyRole.REFUND
        if address in addresses.sweeper_key_addresses:
            return OperatorKeyRole.SWEEPER
        return None

    def choose_sweep_key_address(
        self, addresses: OperatorKeyAddresses, *, unusable_addresses: set[str], active_operation_counts: dict[str, int]
    ) -> str | None:
        """The usable sweep candidate with the fewest active operations, ties to the lowest address; else the refund key
        when it is usable (the money waits in the deposit otherwise); None when no key may sign a sweep."""
        usable = [
            address for address in self.list_sweep_candidate_addresses(addresses) if address not in unusable_addresses
        ]
        if not usable and addresses.refund_key_address not in unusable_addresses:
            usable = [addresses.refund_key_address]
        if not usable:
            return None
        return min(usable, key=lambda address: (active_operation_counts.get(address, 0), address.lower()))

    def get_key_status(self, readings: OperatorKeyReadings, *, address: str) -> OperatorKeyStatus:
        """A key with no state row yet is active: it is adopted on sight."""
        state = next((state for state in readings.key_states if state.operator_address == address), None)
        return state.status if state is not None else OperatorKeyStatus.ACTIVE

    def has_unmined_nonce(self, readings: OperatorKeyReadings, *, address: str) -> bool:
        """The key signed a transaction that is not mined yet, so whatever it signs next waits behind it."""
        latest_nonce = readings.latest_nonce_by_address.get(address)
        next_nonce = readings.next_nonce_by_address.get(address)
        return latest_nonce is not None and next_nonce is not None and next_nonce > latest_nonce

    def is_used_elsewhere(self, readings: OperatorKeyReadings, *, address: str) -> bool:
        """Its ``latest`` nonce is past the allocator's. A key with no state row yet (``reconcile`` before the watcher
        saw it) is adopted, not frozen, on sight."""
        latest_nonce = readings.latest_nonce_by_address.get(address)
        next_nonce = readings.next_nonce_by_address.get(address)
        return (
            any(state.operator_address == address for state in readings.key_states)
            and latest_nonce is not None
            and next_nonce is not None
            and latest_nonce > next_nonce
        )
