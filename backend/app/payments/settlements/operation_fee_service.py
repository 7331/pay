import math

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.models import SettlementPassReadings
from app.payments.settlements.tables import OutgoingAttempt

# Replacement caps: geth and bor need at least 10% more on both; 12.5% clears PLAN.md's 12%.
FEE_BUMP_NUMERATOR = 9
FEE_BUMP_DENOMINATOR = 8


class OperationFeeService:
    """Computes an outgoing transaction's fee caps, for a first attempt and for a replacement. Fees are EIP-1559:
    tip = max(node suggestion, chain minimum), max fee = 2 x base fee + tip, both capped at the chain's
    ``maximum_fee_per_gas_gwei``."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()

    def raise_fee(self, previous: int, *, current: int) -> int:
        return max(math.ceil(previous * FEE_BUMP_NUMERATOR / FEE_BUMP_DENOMINATOR), current)

    def compute_fee_caps(self, chain: EVMChainConfiguration, *, readings: SettlementPassReadings) -> tuple[int, int]:
        """(max fee, tip) per PLAN.md section 5, neither above the chain's fee cap."""
        if readings.suggested_max_priority_fee_per_gas is None:
            raise ValueError("the pass read no priority fee suggestion")
        fee_cap = self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)
        priority_fee = min(
            max(
                readings.suggested_max_priority_fee_per_gas,
                self.chain_facts_service.get_minimum_priority_fee_per_gas_wei(chain),
            ),
            fee_cap,
        )
        return min(2 * readings.block_heads.latest.base_fee_per_gas + priority_fee, fee_cap), priority_fee

    def compute_replacement_fee_caps(
        self, chain: EVMChainConfiguration, *, newest_attempt: OutgoingAttempt, readings: SettlementPassReadings
    ) -> tuple[int, int] | None:
        """(max fee, tip) of a replacement: both raised by the replacement margin over the newest attempt, at least the
        current ones, under the chain's fee cap; None when a full raise no longer fits (the attempt waits for the base
        fee to come down)."""
        fee_cap = self.chain_facts_service.get_maximum_fee_per_gas_wei(chain)
        if self.raise_fee(newest_attempt.max_fee_per_gas, current=0) > fee_cap:
            return None
        current_max_fee, current_priority_fee = self.compute_fee_caps(chain, readings=readings)
        priority_fee = min(
            self.raise_fee(newest_attempt.max_priority_fee_per_gas, current=current_priority_fee), fee_cap
        )
        max_fee = min(
            max(
                self.raise_fee(newest_attempt.max_fee_per_gas, current=current_max_fee),
                2 * readings.block_heads.latest.base_fee_per_gas + priority_fee,
            ),
            fee_cap,
        )
        return max_fee, priority_fee
