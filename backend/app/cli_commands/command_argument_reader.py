"""Reads the arguments several commands take; a wrong one ends the command with a usage error naming its option."""

from eth_utils import to_checksum_address
import typer

from app.payments.chains.enabled_chains import read_enabled_chains
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration


def get_enabled_chain(chain_key: str) -> ChainConfiguration:
    for enabled_chain in read_enabled_chains():
        if enabled_chain.key == chain_key:
            return enabled_chain
    raise typer.BadParameter(f"{chain_key} is not an enabled chain (PAY_ENABLED_CHAINS)", param_hint="--chain")


def require_chain_with_operator_keys(chain_key: str) -> None:
    match get_enabled_chain(chain_key):
        case EVMChainConfiguration():
            return
        case _:
            raise typer.BadParameter(
                f"{chain_key} is a Monero chain, which has no operator keys and no treasury", param_hint="--chain"
            )


def read_checksum_address(address: str, *, option_name: str) -> str:
    try:
        return to_checksum_address(address)
    except ValueError as error:
        raise typer.BadParameter("not an address", param_hint=option_name) from error
