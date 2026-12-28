from app.infrastructure.safe_api.models import TokenAllowance
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration, TopUpRule
from app.payments.settlements.enums import OperationKind, OperatorKeyStatus
from app.payments.settlements.models import OperatorKeyFinding, OperatorKeyReadings
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.payments.settlements.operator_key_facts_service import OperatorKeyFactsService
from app.payments.settlements.operator_keys import OperatorKeyAddresses, OperatorKeyStateValue


class OperatorKeyMaintenanceDecisions:
    """The operator key look's decisions and the findings they word (``operator_key_maintenance_service.py``), from one
    look's readings: nothing is read or written here."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.operation_facts_service = OperationFactsService()
        self.operator_key_facts_service = OperatorKeyFactsService()

    def list_top_up_sending_addresses(
        self, key_addresses: OperatorKeyAddresses, *, readings: OperatorKeyReadings
    ) -> list[str]:
        """Keys that may send a top-up this look, for themselves or for a key with no gas: active, not used elsewhere, and
        not backing off a failure of its own."""
        failed_sender_addresses = {
            operation.operator_address
            for operation in readings.recently_failed_top_ups
            if self.operation_facts_service.is_sender_failure(operation)
        }
        return [
            address
            for address in self.operator_key_facts_service.list_all_addresses(key_addresses)
            if self.operator_key_facts_service.get_key_status(readings, address=address) == OperatorKeyStatus.ACTIVE
            and not self.operator_key_facts_service.is_used_elsewhere(readings, address=address)
            and address not in failed_sender_addresses
        ]

    def read_remaining_native_by_sending_address(
        self, chain: EVMChainConfiguration, *, readings: OperatorKeyReadings, sending_addresses: list[str]
    ) -> dict[str, int]:
        """The native coin each sending key has free: what it holds less what its unmined transactions may cost, before
        the top-ups decided this look take their gas from it."""
        return {
            address: native_balance - readings.unmined_native_cost_by_address.get(address, 0)
            for address in sending_addresses
            if (
                native_balance := readings.balances.get(address, {}).get(
                    self.chain_facts_service.get_native_asset(chain).symbol
                )
            )
            is not None
        }

    def build_key_used_elsewhere_finding(
        self,
        chain: EVMChainConfiguration,
        *,
        address: str,
        state: OperatorKeyStateValue | None,
        label: str,
        remove_delegate_instruction: str,
    ) -> OperatorKeyFinding:
        return OperatorKeyFinding(
            problem_key=f"operator_key_used_elsewhere:{chain.key}:{state.key_id if state is not None else address}",
            alert_kind="operator_key_used_elsewhere",
            message=f"{label} on {chain.name} was used outside pay-7331 (its nonce passed what the "
            "gateway handed out): it is frozen and signs nothing here. "
            + remove_delegate_instruction
            + "Move what it holds and replace it; `operator unfreeze-key` only if that use was yours.",
            columns={"key": label, "status": "frozen", "detail": state.reason if state else ""},
        )

    def find_busy_top_up_asset_symbols(self, address: str, *, readings: OperatorKeyReadings) -> set[str | None]:
        """The assets a key already has a top-up for: active, failed not by its sender's fault, or final in a block the
        balance read cannot show yet."""
        unseen_final_top_ups = [
            operation
            for operation in readings.recently_final_top_ups
            if operation.block_number is None
            or readings.balances_block_number is None
            or operation.block_number > readings.balances_block_number
        ]
        return {
            operation.asset_symbol
            for operation in [
                *readings.active_key_operations,
                *(
                    operation
                    for operation in readings.recently_failed_top_ups
                    if not self.operation_facts_service.is_sender_failure(operation)
                ),
                *unseen_final_top_ups,
            ]
            if operation.kind == OperationKind.TOP_UP and operation.recipient_address == address
        }

    def choose_top_up_sender_address(
        self,
        address: str,
        *,
        gas_cost: int,
        readings: OperatorKeyReadings,
        sending_addresses: list[str],
        remaining_native_by_address: dict[str, int],
    ) -> str | None:
        """The key itself when it may send and can pay the gas, else the other sending key with the most native coin.
        Never a key with an unmined nonce for itself: its top-up would wait behind a transaction that may be stuck."""
        if (
            address in sending_addresses
            and not self.operator_key_facts_service.has_unmined_nonce(readings, address=address)
            and remaining_native_by_address.get(address, 0) >= gas_cost
        ):
            return address
        return self.find_other_top_up_sender(
            address,
            gas_cost=gas_cost,
            remaining_native_by_address=remaining_native_by_address,
            sending_addresses=sending_addresses,
        )

    def can_top_itself_up_later(
        self,
        chain: EVMChainConfiguration,
        *,
        address: str,
        gas_cost: int,
        readings: OperatorKeyReadings,
        sending_addresses: list[str],
    ) -> bool:
        """The key holds enough for its own top-up's gas and sends it once its unmined transactions are mined."""
        native_symbol = self.chain_facts_service.get_native_asset(chain).symbol
        return (
            address in sending_addresses
            and self.operator_key_facts_service.has_unmined_nonce(readings, address=address)
            and (readings.balances.get(address, {}).get(native_symbol) or 0) >= gas_cost
        )

    def build_top_up_gas_short_finding(
        self,
        chain: EVMChainConfiguration,
        *,
        label: str,
        rule: TopUpRule,
        asset: AssetConfiguration,
        balance_text: str,
        problem_suffix: str,
    ) -> OperatorKeyFinding:
        return OperatorKeyFinding(
            problem_key=f"top_up_gas_short:{problem_suffix}",
            alert_kind="top_up_gas_short",
            message=f"{label} on {chain.name} holds {balance_text}, below its {rule.low_amount}, and "
            f"neither it nor another active key can pay a top-up's gas: send it "
            f"{self.chain_facts_service.get_native_asset(chain).symbol} by hand.",
            columns={"key": label, "asset": asset.symbol, "holds": balance_text, "problem": "no gas"},
        )

    def build_allowance_exhausted_finding(
        self,
        chain: EVMChainConfiguration,
        *,
        label: str,
        rule: TopUpRule,
        asset: AssetConfiguration,
        allowance: TokenAllowance | None,
        balance_text: str,
        problem_suffix: str,
    ) -> OperatorKeyFinding:
        allowance_text = (
            "has no treasury allowance: run `treasury setup-transactions`"
            if allowance is None or allowance.amount == 0
            else "has used up its treasury allowance until its daily reset: raise it in the Safe or wait"
        )
        return OperatorKeyFinding(
            problem_key=f"allowance_exhausted:{problem_suffix}",
            alert_kind="allowance_exhausted",
            message=f"{label} on {chain.name} holds {balance_text}, below its {rule.low_amount}, and {allowance_text}.",
            columns={"key": label, "asset": asset.symbol, "holds": balance_text, "problem": "allowance"},
        )

    def find_other_top_up_sender(
        self, address: str, *, gas_cost: int, remaining_native_by_address: dict[str, int], sending_addresses: list[str]
    ) -> str | None:
        """The other sending key with the most native coin left this look, when it can pay the top-up's gas."""
        candidates = [
            (remaining_native_by_address.get(candidate, 0), candidate)
            for candidate in sending_addresses
            if candidate != address
        ]
        if not candidates:
            return None
        native_balance, candidate = max(candidates)
        return candidate if native_balance >= gas_cost else None
