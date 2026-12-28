"""What one look at a chain's operator keys decides and which findings it words, from that look's readings alone
(``operator_key_maintenance_service.py``): nothing is read or written here."""

from collections import Counter
from datetime import timedelta

from app.infrastructure.safe_api.client import SafeAPIClient
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration, TopUpRule
from app.payments.settlements.enums import (
    OperationFailureReason,
    OperationKind,
    OperationStatus,
    OperatorKeyStatus,
)
from app.payments.settlements.models import OperatorKeyPlan, OperatorKeyReadings, ReconciliationFinding
from app.payments.settlements.operation_gas_service import OperationGasService
from app.payments.settlements.tables import OutgoingOperation
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

# executeAllowanceTransfer of a token through a Safe module: about 90k gas; headroom for a cold Safe.
TOP_UP_GAS_ESTIMATE = 150_000
KEY_OPERATION_STUCK_AGE = timedelta(minutes=30)
TOP_UP_RETRY_AFTER_FAILURE = timedelta(minutes=30)
# A failed top-up whose sender was at fault backs off that key as a sender for ``TOP_UP_RETRY_AFTER_FAILURE``, not the
# key it fills: another key can send it on the next look (2026-10-14).
SENDER_FAILURE_REASONS = frozenset(
    {
        OperationFailureReason.OPERATOR_KEY_UNUSABLE,
        OperationFailureReason.OPERATOR_KEY_RETIRED,
        OperationFailureReason.OPERATOR_GAS_SHORT,
        OperationFailureReason.OPERATOR_KEY_FROZEN,
    }
)


class OperatorKeyMaintenanceDecisions:
    def __init__(
        self,
        *,
        chain: EVMChainConfiguration,
        key_addresses: dict[str, OperatorKeyRole],
        operation_gas_service: OperationGasService,
    ) -> None:
        self.chain = chain
        self.key_addresses = key_addresses
        self.operation_gas_service = operation_gas_service
        self.chain_facts_service = ChainFactsService()
        self.asset_facts_service = AssetFactsService()
        self.safe_api_client = SafeAPIClient()
        self.decimal_amount_formatter = DecimalAmountFormatter()
        self.has_enabled_treasury = self.chain_facts_service.has_enabled_treasury(chain)
        self.native_asset = self.chain_facts_service.get_native_asset(chain)

    def decide(self, readings: OperatorKeyReadings) -> OperatorKeyPlan:
        freezes: dict[str, str] = {}
        top_ups: list[OutgoingOperation] = []
        treasury_returns: list[OutgoingOperation] = []
        findings: list[ReconciliationFinding] = []
        # What each sending key and the Safe have left once the top-ups booked before and those already decided this
        # look took their gas and their amount.
        remaining_native_by_sender = self.compute_remaining_native_by_sender(readings)
        remaining_treasury_balances = self.compute_remaining_treasury_balances(readings)
        for address in self.key_addresses:
            if (status := self.get_key_status(address, readings=readings)) == OperatorKeyStatus.RETIRED:
                # Never frozen: its owner may empty it by hand; only its returns to the Safe still sign (runner).
                if self.has_enabled_treasury:
                    treasury_returns.extend(self.decide_treasury_returns(address, readings=readings))
                continue
            if status == OperatorKeyStatus.FROZEN or self.is_used_elsewhere(address, readings=readings):
                if status != OperatorKeyStatus.FROZEN:
                    freezes[address] = (
                        f"used elsewhere: latest nonce {readings.latest_nonce_by_address.get(address)}, "
                        f"allocator next {readings.next_nonce_by_address.get(address)}"
                    )
                findings.append(self.build_key_used_elsewhere_finding(address, readings=readings))
                continue
            if self.has_enabled_treasury:
                key_top_ups, key_findings = self.decide_top_ups(
                    address,
                    readings=readings,
                    remaining_native_by_sender=remaining_native_by_sender,
                    remaining_treasury_balances=remaining_treasury_balances,
                )
                top_ups.extend(key_top_ups)
                findings.extend(key_findings)
        if self.has_enabled_treasury:
            findings.extend(self.find_treasury_low(readings))
        findings.extend(self.find_key_operation_problems(readings))
        return OperatorKeyPlan(freezes=freezes, top_ups=top_ups, treasury_returns=treasury_returns, findings=findings)

    # What the readings say about a key

    def get_key_status(self, address: str, *, readings: OperatorKeyReadings) -> OperatorKeyStatus:
        """A key with no state row yet is active: it is adopted on sight."""
        state = readings.key_states.get(address)
        return state.status if state is not None else OperatorKeyStatus.ACTIVE

    def has_unmined_nonce(self, address: str, *, readings: OperatorKeyReadings) -> bool:
        """The key signed a transaction that is not mined yet, so whatever it signs next waits behind it."""
        latest_nonce = readings.latest_nonce_by_address.get(address)
        next_nonce = readings.next_nonce_by_address.get(address)
        return latest_nonce is not None and next_nonce is not None and next_nonce > latest_nonce

    def is_used_elsewhere(self, address: str, *, readings: OperatorKeyReadings) -> bool:
        """Its ``latest`` nonce is past the allocator's. A key with no state row yet (``reconcile`` before the watcher
        saw it) is adopted, not frozen, on sight."""
        latest_nonce = readings.latest_nonce_by_address.get(address)
        next_nonce = readings.next_nonce_by_address.get(address)
        return (
            address in readings.key_states
            and latest_nonce is not None
            and next_nonce is not None
            and latest_nonce > next_nonce
        )

    def list_recently_failed_top_ups(self, readings: OperatorKeyReadings) -> list[OutgoingOperation]:
        """Without those that would only have waited behind their key's unmined transactions: nobody's fault."""
        return [
            operation
            for operation in readings.recently_failed_key_operations
            if operation.kind == OperationKind.TOP_UP
            and operation.failure_reason != OperationFailureReason.TOP_UP_BEHIND_UNMINED_NONCE
        ]

    def build_key_label(self, address: str, *, readings: OperatorKeyReadings) -> str:
        """How alerts name a key: its row id, role and address, so the operator can send to it."""
        if (state := readings.key_states.get(address)) is None:
            return f"A new {self.key_addresses.get(address, 'unconfigured')} key ({address})"
        return f"Operator key {state.id} ({self.key_addresses.get(address, state.role)}, {address})"

    def get_key_reference(self, address: str, *, readings: OperatorKeyReadings) -> str:
        state = readings.key_states.get(address)
        return str(state.id) if state is not None else "new"

    def build_key_used_elsewhere_finding(self, address: str, *, readings: OperatorKeyReadings) -> ReconciliationFinding:
        state = readings.key_states.get(address)
        label = self.build_key_label(address, readings=readings)
        remove_delegate_instruction = (
            "Its treasury allowance still lets it pull up to a day's allowance from the Safe to any address: remove "
            f"its delegate NOW: `docker exec pay-7331-watcher python -m app.cli treasury setup-transactions --chain "
            f"{self.chain.key} > removal.json` lists `removeDelegate` for it; load that file in the Safe app's Transaction "
            "Builder and sign it. "
            if self.has_enabled_treasury
            else ""
        )
        return ReconciliationFinding(
            problem_key=f"operator_key_used_elsewhere:{self.chain.key}:{state.id if state is not None else address}",
            alert_kind="operator_key_used_elsewhere",
            message=f"{label} on {self.chain.name} was used outside pay-7331 (its nonce passed what the "
            "gateway handed out): it is frozen and signs nothing here. "
            + remove_delegate_instruction
            + "Move what it holds and replace it; `operator unfreeze-key` only if that use was yours.",
            columns={"key": label, "status": "frozen", "detail": state.reason if state is not None else ""},
        )

    # Top-ups

    def list_top_up_sender_addresses(self, readings: OperatorKeyReadings) -> list[str]:
        """The keys that may send a top-up this look, for themselves or for a key with no gas: active, not used
        elsewhere, and not backing off a failure of their own."""
        failed_sender_addresses = {
            operation.operator_address
            for operation in self.list_recently_failed_top_ups(readings)
            if operation.failure_reason in SENDER_FAILURE_REASONS
        }
        return [
            address
            for address in self.key_addresses
            if self.get_key_status(address, readings=readings) == OperatorKeyStatus.ACTIVE
            and not self.is_used_elsewhere(address, readings=readings)
            and address not in failed_sender_addresses
        ]

    def compute_remaining_native_by_sender(self, readings: OperatorKeyReadings) -> dict[str, int]:
        """The native coin each sending key has free: what it holds less what its unmined transactions may cost and the
        gas of its booked top-ups. A key whose balance could not be read is left out."""
        # A ``broadcast`` one's gas is in the unmined cost already.
        booked_top_up_counts = Counter(
            operation.operator_address
            for operation in self.list_top_ups_missing_from_balances(readings)
            if operation.status != OperationStatus.BROADCAST
        )
        return {
            address: native_balance
            - readings.unmined_native_cost_by_address.get(address, 0)
            - booked_top_up_counts[address] * TOP_UP_GAS_ESTIMATE * readings.gas_price
            for address in self.list_top_up_sender_addresses(readings)
            if (native_balance := readings.balances[address][self.native_asset.symbol]) is not None
        }

    def list_top_ups_missing_from_balances(self, readings: OperatorKeyReadings) -> list[OutgoingOperation]:
        """The booked top-ups the balance read cannot show yet: not mined, or mined in a later block. One sent back to
        ``broadcast`` by a reorganization still has its old block, so the status decides first."""
        return [
            operation
            for operation in [*readings.active_key_operations, *readings.recently_final_top_ups]
            if operation.kind == OperationKind.TOP_UP
            and (
                operation.status not in {OperationStatus.MINED, OperationStatus.FINAL}
                or operation.block_number is None
                or readings.balances_block_number is None
                or operation.block_number > readings.balances_block_number
            )
        ]

    def compute_remaining_treasury_balances(self, readings: OperatorKeyReadings) -> dict[str, int]:
        """What the Safe holds of each coin less its booked top-ups; a coin that could not be read is left out."""
        remaining_balances = {symbol: held for symbol, held in readings.treasury_balances.items() if held is not None}
        for operation in self.list_top_ups_missing_from_balances(readings):
            if operation.asset_symbol is None or operation.amount_base_units is None:
                raise ValueError(f"top-up {operation.id} lacks its asset or amount")
            if operation.asset_symbol in remaining_balances:
                remaining_balances[operation.asset_symbol] -= operation.amount_base_units
        return remaining_balances

    def find_busy_top_up_asset_symbols(self, address: str, *, readings: OperatorKeyReadings) -> set[str | None]:
        """The assets a key already has a top-up for: active, failed not by its sender's fault, or final in a block the
        balance read cannot show yet."""
        return {
            operation.asset_symbol
            for operation in [
                *readings.active_key_operations,
                *(
                    operation
                    for operation in self.list_recently_failed_top_ups(readings)
                    if operation.failure_reason not in SENDER_FAILURE_REASONS
                ),
                *self.list_top_ups_missing_from_balances(readings),
            ]
            if operation.kind == OperationKind.TOP_UP and operation.recipient_address == address
        }

    def choose_top_up_sender_address(
        self,
        address: str,
        *,
        gas_cost: int,
        readings: OperatorKeyReadings,
        remaining_native_by_sender: dict[str, int],
    ) -> str | None:
        """The key itself when it may send and can pay the gas, else the other sending key with the most native coin.
        Never a key with an unmined nonce for itself: its top-up would wait behind a transaction that may be stuck."""
        if (
            address in remaining_native_by_sender
            and not self.has_unmined_nonce(address, readings=readings)
            and remaining_native_by_sender[address] >= gas_cost
        ):
            return address
        other_senders = [
            (remaining_native, sender)
            for sender, remaining_native in remaining_native_by_sender.items()
            if sender != address and remaining_native >= gas_cost
        ]
        return max(other_senders)[1] if other_senders else None

    def can_top_itself_up_later(
        self,
        address: str,
        *,
        gas_cost: int,
        readings: OperatorKeyReadings,
        remaining_native_by_sender: dict[str, int],
    ) -> bool:
        """The key holds enough for its own top-up's gas and sends it once its unmined transactions are mined."""
        return (
            address in remaining_native_by_sender
            and self.has_unmined_nonce(address, readings=readings)
            and (native_balance := readings.balances[address][self.native_asset.symbol]) is not None
            and native_balance >= gas_cost
        )

    def decide_top_ups(
        self,
        address: str,
        *,
        readings: OperatorKeyReadings,
        remaining_native_by_sender: dict[str, int],
        remaining_treasury_balances: dict[str, int],
    ) -> tuple[list[OutgoingOperation], list[ReconciliationFinding]]:
        """The top-ups the key gets now and why it gets none for a coin it is low on. Takes each top-up's gas and amount
        out of the two remaining balances."""
        balances = readings.balances[address]
        busy_symbols = self.find_busy_top_up_asset_symbols(address, readings=readings)
        gas_cost = TOP_UP_GAS_ESTIMATE * readings.gas_price
        top_ups: list[OutgoingOperation] = []
        findings: list[ReconciliationFinding] = []
        for rule in self.chain_facts_service.list_top_up_rules(self.chain, role=self.key_addresses[address]):
            if (
                (asset := self.chain_facts_service.find_asset(self.chain, symbol=rule.asset_symbol)) is None
                or (balance := balances.get(rule.asset_symbol)) is None
                or balance >= self.asset_facts_service.convert_to_base_units(asset, amount=rule.low_amount)
                or rule.asset_symbol in busy_symbols
            ):
                continue
            sender_address = self.choose_top_up_sender_address(
                address,
                gas_cost=gas_cost,
                readings=readings,
                remaining_native_by_sender=remaining_native_by_sender,
            )
            if sender_address is None:
                # A key whose native balance could not be read may still have the gas: the next look knows.
                if len(remaining_native_by_sender) == len(
                    self.list_top_up_sender_addresses(readings)
                ) and not self.can_top_itself_up_later(
                    address,
                    gas_cost=gas_cost,
                    readings=readings,
                    remaining_native_by_sender=remaining_native_by_sender,
                ):
                    findings.append(
                        self.build_low_key_finding(
                            address,
                            readings=readings,
                            rule=rule,
                            asset=asset,
                            alert_kind="top_up_gas_short",
                            explanation="neither it nor another active key can pay a top-up's gas: send it "
                            f"{self.native_asset.symbol} by hand",
                            problem="no gas",
                        )
                    )
                continue
            if (allowance := readings.allowances[address][asset.symbol]) is None:
                allowance_explanation = "its treasury allowance could not be read: check the chain's allowance module"
                available = 0
            else:
                allowance_explanation = (
                    "has no treasury allowance: run `treasury setup-transactions`"
                    if allowance.amount == 0
                    else "has used up its treasury allowance until its daily reset: raise it in the Safe or wait"
                )
                available = self.safe_api_client.compute_available_allowance(
                    allowance, block_timestamp=readings.block_timestamp
                )
            if available <= 0:
                findings.append(
                    self.build_low_key_finding(
                        address,
                        readings=readings,
                        rule=rule,
                        asset=asset,
                        alert_kind="allowance_exhausted",
                        explanation=allowance_explanation,
                        problem="allowance",
                    )
                )
                continue
            # An empty or unreadable Safe is ``treasury_low``'s alert; one whose coin is booked already waits for the
            # next look.
            if (treasury_balance := remaining_treasury_balances.get(asset.symbol)) is None or (
                amount := min(
                    self.asset_facts_service.convert_to_base_units(asset, amount=rule.target_amount) - balance,
                    available,
                    treasury_balance,
                )
            ) <= 0:
                continue
            remaining_native_by_sender[sender_address] -= gas_cost
            remaining_treasury_balances[asset.symbol] -= amount
            top_ups.append(
                OutgoingOperation(
                    kind=OperationKind.TOP_UP,
                    status=OperationStatus.PENDING,
                    chain_key=self.chain.key,
                    # The key that sends it: the key it fills, or another that pays its gas.
                    operator_address=sender_address,
                    # The Safe it pulls from; the runner fails it once that is no longer the configured one.
                    destination_address=self.chain.treasury.treasury_safe_address,
                    recipient_address=address,
                    asset_symbol=asset.symbol,
                    token_address=asset.token_address,
                    amount_base_units=amount,
                )
            )
        return top_ups, findings

    def build_low_key_finding(
        self,
        address: str,
        *,
        readings: OperatorKeyReadings,
        rule: TopUpRule,
        asset: AssetConfiguration,
        alert_kind: str,
        explanation: str,
        problem: str,
    ) -> ReconciliationFinding:
        """A key below its low amount that gets no top-up."""
        label = self.build_key_label(address, readings=readings)
        balance_text = self.format_amount(readings.balances[address][rule.asset_symbol], asset=asset)
        return ReconciliationFinding(
            problem_key=f"{alert_kind}:{self.chain.key}:{self.get_key_reference(address, readings=readings)}:{asset.symbol}",
            alert_kind=alert_kind,
            message=f"{label} on {self.chain.name} holds {balance_text} {asset.symbol}, below its {rule.low_amount}, and "
            f"{explanation}.",
            columns={
                "key": label,
                "asset": asset.symbol,
                "holds": f"{balance_text} {asset.symbol}",
                "problem": problem,
            },
        )

    def format_amount(self, amount: int | None, *, asset: AssetConfiguration) -> str:
        return (
            "unreadable"
            if amount is None
            else self.decimal_amount_formatter.format_base_units(amount, decimals=asset.decimals)
        )

    # The treasury

    def decide_treasury_returns(self, address: str, *, readings: OperatorKeyReadings) -> list[OutgoingOperation]:
        """A retired key whose signed transactions are all final, with no return under way and no top-up another key
        still sends it: its tokens first, then its native coin once (a top-up landing after that would stay on the key).
        Work it never signed does not hold this up, since a retired key signs nothing more."""
        if address in readings.addresses_with_signed_operations or any(
            (operation.kind == OperationKind.TREASURY_RETURN and operation.operator_address == address)
            or (operation.kind == OperationKind.TOP_UP and operation.recipient_address == address)
            for operation in readings.active_key_operations
        ):
            return []
        # One failed: the next try waits, tokens and native coin alike (the native return comes last anyway).
        if any(
            operation.kind == OperationKind.TREASURY_RETURN and operation.operator_address == address
            for operation in readings.recently_failed_key_operations
        ):
            return []
        balances = readings.balances.get(address, {})
        native_balance = balances.get(self.native_asset.symbol)
        assets = self.chain_facts_service.list_top_up_assets(self.chain)
        token_returns = [
            self.build_treasury_return(address, asset=asset, amount_base_units=balance)
            for asset in assets
            if asset.token_address is not None and (balance := balances.get(asset.symbol))
        ]
        if (
            token_returns
            or native_balance is None
            or any(balances.get(asset.symbol) is None for asset in assets)
            or address in readings.final_native_return_addresses
        ):
            return token_returns
        amount = native_balance - self.operation_gas_service.compute_treasury_return_gas_reserve(
            self.chain, estimated_gas=readings.native_return_estimated_gas_by_address.get(address)
        )
        if amount <= 0:
            return []
        return [self.build_treasury_return(address, asset=self.native_asset, amount_base_units=amount)]

    def build_treasury_return(
        self, address: str, *, asset: AssetConfiguration, amount_base_units: int
    ) -> OutgoingOperation:
        return OutgoingOperation(
            kind=OperationKind.TREASURY_RETURN,
            status=OperationStatus.PENDING,
            chain_key=self.chain.key,
            operator_address=address,
            recipient_address=self.chain.treasury.treasury_safe_address,
            asset_symbol=asset.symbol,
            token_address=asset.token_address,
            amount_base_units=amount_base_units,
        )

    def find_treasury_low(self, readings: OperatorKeyReadings) -> list[ReconciliationFinding]:
        findings: list[ReconciliationFinding] = []
        for asset in self.chain_facts_service.list_top_up_assets(self.chain):
            needed = sum(
                self.asset_facts_service.convert_to_base_units(asset, amount=rule.daily_allowance_amount)
                for address, role in self.key_addresses.items()
                if self.get_key_status(address, readings=readings) == OperatorKeyStatus.ACTIVE
                for rule in self.chain_facts_service.list_top_up_rules(self.chain, role=role)
                if rule.asset_symbol == asset.symbol
            )
            held = readings.treasury_balances.get(asset.symbol)
            if needed == 0 or (held is not None and held >= needed):
                continue
            held_reading_text = (
                "an unreadable amount of"
                if held is None
                else self.decimal_amount_formatter.format_base_units_for_reading(held, decimals=asset.decimals)
            )
            findings.append(
                ReconciliationFinding(
                    problem_key=f"treasury_low:{self.chain.key}:{asset.symbol}",
                    alert_kind="treasury_low",
                    message=f"The {self.chain.name} treasury Safe {self.chain.treasury.treasury_safe_address}, which tops "
                    f"up pay-7331's operator keys, holds {held_reading_text} {asset.symbol}, less than one day of the "
                    f"keys' allowances ({self.format_amount(needed, asset=asset)} {asset.symbol}): once it is empty the "
                    f"keys stop being topped up. Send {asset.symbol} on {self.chain.name} to the Safe.",
                    columns={
                        "key": "treasury Safe",
                        "asset": asset.symbol,
                        "holds": self.format_amount(held, asset=asset),
                        "problem": "low",
                    },
                )
            )
        return findings

    # The key operations under way or just failed

    def find_key_operation_problems(self, readings: OperatorKeyReadings) -> list[ReconciliationFinding]:
        retry_minutes = int(TOP_UP_RETRY_AFTER_FAILURE.total_seconds() // 60)
        return [
            *(
                self.build_key_operation_finding(
                    operation,
                    problem_key=f"operation_stuck:{operation.id}",
                    alert_kind="operation_stuck",
                    message=f"{operation.kind.value.capitalize()} {operation.id} of "
                    f"{self.build_keys_text(operation, readings=readings)} on {self.chain.name} is still "
                    f"{operation.status.value} after {int(KEY_OPERATION_STUCK_AGE.total_seconds() // 60)} minutes.",
                    problem=f"{operation.kind.value} {operation.status.value}",
                )
                for operation in readings.active_key_operations
                if operation.created_at < readings.read_at - KEY_OPERATION_STUCK_AGE
            ),
            *(
                self.build_key_operation_finding(
                    operation,
                    problem_key=f"top_up_failed:{operation.id}",
                    alert_kind="top_up_failed",
                    message=f"A {operation.asset_symbol} top-up of "
                    f"{self.build_keys_text(operation, readings=readings)} on {self.chain.name} failed ({operation.failure_reason}); "
                    + (
                        f"its sender sends no top-up for {retry_minutes} minutes, another key may send it now. "
                        "Check that key's gas and status with `operator list-keys`."
                        if operation.failure_reason in SENDER_FAILURE_REASONS
                        else f"the next try waits {retry_minutes} minutes. Check the treasury setup with `treasury status`."
                    ),
                    problem=f"top_up failed: {operation.failure_reason}",
                )
                for operation in self.list_recently_failed_top_ups(readings)
            ),
            *(
                self.build_key_operation_finding(
                    operation,
                    problem_key=f"treasury_return_failed:{self.chain.key}:"
                    f"{self.get_key_reference(operation.operator_address, readings=readings)}:{operation.asset_symbol}",
                    alert_kind="treasury_return_failed",
                    message=f"A {operation.asset_symbol} treasury return of "
                    f"{self.build_keys_text(operation, readings=readings)} on {self.chain.name} failed "
                    f"({operation.failure_reason}); the next try waits {retry_minutes} minutes. Check the key's gas and "
                    "the treasury Safe with `operator list-keys`, or move what it holds by hand.",
                    problem=f"treasury_return failed: {operation.failure_reason}",
                )
                for operation in readings.recently_failed_key_operations
                if operation.kind == OperationKind.TREASURY_RETURN
            ),
        ]

    def build_key_operation_finding(
        self, operation: OutgoingOperation, *, problem_key: str, alert_kind: str, message: str, problem: str
    ) -> ReconciliationFinding:
        return ReconciliationFinding(
            problem_key=problem_key,
            alert_kind=alert_kind,
            message=message,
            # A treasury Safe's creation moves no coin.
            columns={
                "key": str(operation.id),
                **({"asset": operation.asset_symbol} if operation.asset_symbol is not None else {}),
                "holds": "",
                "problem": problem,
            },
        )

    def build_keys_text(self, operation: OutgoingOperation, *, readings: OperatorKeyReadings) -> str:
        """The key an operation is for, and for a top-up another key sends, that sender."""
        operator_label = self.build_key_label(operation.operator_address, readings=readings).lower()
        if (
            operation.kind != OperationKind.TOP_UP
            or operation.recipient_address is None
            or operation.recipient_address == operation.operator_address
        ):
            return operator_label
        recipient_label = self.build_key_label(operation.recipient_address, readings=readings).lower()
        return f"{recipient_label}, sent by {operator_label}"
