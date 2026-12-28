from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration, MoneroChainConfiguration
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.settlements.operator_keys import OperatorKeyRing


class OperatorKeyRingReader:
    """The operator keys of the processes that hold them: the watcher, and the CLI run in its container."""

    def read_operator_key_rings(self, enabled_chains: list[ChainConfiguration]) -> dict[str, OperatorKeyRing]:
        """Each enabled chain's refund and sweeper keys; a chain with no refund key is absent."""
        operator_key_rings: dict[str, OperatorKeyRing] = {}
        for chain in enabled_chains:
            match chain:
                case EVMChainConfiguration():
                    key_ring = SettlementConfigurationReader().read_operator_key_ring(chain.key)
                    if key_ring is not None:
                        operator_key_rings[chain.key] = key_ring
                case MoneroChainConfiguration():
                    continue
        return operator_key_rings

    def collect_key_addresses(
        self, operator_key_rings: dict[str, OperatorKeyRing]
    ) -> dict[str, dict[str, OperatorKeyRole]]:
        return {chain_key: key_ring.addresses for chain_key, key_ring in operator_key_rings.items()}
