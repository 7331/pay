from eth_utils import to_checksum_address
import typer

from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration


class CommandArgumentReader:
    """Reads the arguments several commands take; a refused one ends the command with a usage error naming its option."""

    def get_enabled_chain(self, chain_key: str) -> ChainConfiguration:
        enabled_chains = {
            enabled_chain.key: enabled_chain for enabled_chain in EnabledChainsReader().read_enabled_chains()
        }
        if chain_key not in enabled_chains:
            raise typer.BadParameter(f"{chain_key} is not an enabled chain (PAY_ENABLED_CHAINS)", param_hint="--chain")
        return enabled_chains[chain_key]

    def require_chain_with_operator_keys(self, chain_key: str) -> None:
        match self.get_enabled_chain(chain_key):
            case EVMChainConfiguration():
                return
            case _:
                raise typer.BadParameter(
                    f"{chain_key} is a Monero chain, which has no operator keys and no treasury", param_hint="--chain"
                )

    def read_checksum_address(self, address: str, *, option_name: str) -> str:
        try:
            return to_checksum_address(address)
        except ValueError as error:
            raise typer.BadParameter("not an address", param_hint=option_name) from error
