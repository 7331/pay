"""Finds a deposit again when Postgres is lost (``recover-deposit``, PLAN.md section 3). It works out the salt from the
invoice id and ``PAY_INVOICE_SALT_SEED``, asks the factory for the address and reads its balances. It sends nothing and
needs no database."""

import re

from eth_utils import is_address, to_checksum_address

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import Multicall3Result
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.invoices.deposit_salts import InvoiceSaltDeriver
from app.payments.invoices.models import (
    RecoveredDeposit,
    RecoveredDepositBalance,
)
from app.payments.invoices.wiring import InvoiceWiring

INVOICE_ID_PATTERN = r"inv_[0-9A-Za-z]+"


class DepositRecoveryService:
    """Built on the process's invoice wiring alone: chains, their RPC clients and factories, and the seed."""

    def __init__(self, wiring: InvoiceWiring) -> None:
        self.wiring = wiring
        self.multicall3_codec = Multicall3Codec()

    async def recover_deposit(
        self, invoice_id: str, *, destination_address: str, chain_key: str, logged_deposit_address: str | None = None
    ) -> RecoveredDeposit:
        if not re.fullmatch(INVOICE_ID_PATTERN, invoice_id):
            raise ValueError("invoice id: inv_ followed by letters and digits")
        if not is_address(destination_address):
            raise ValueError("destination: a 0x address is required")
        destination_address = to_checksum_address(destination_address)
        chain = self.wiring.chains_service.get_evm_chain(chain_key)
        factory_client = self.wiring.factory_clients.get(chain.key)
        if factory_client is None:
            raise ValueError(f"no deposit factory is configured on {chain.key}")
        invoice_salt = InvoiceSaltDeriver().derive_invoice_salt(
            invoice_id, invoice_salt_seed=self.wiring.invoice_settings.invoice_salt_seed
        )

        async def predict_and_read_balances(endpoint: EVMRPCEndpoint) -> tuple[str, list[Multicall3Result]]:
            deposit_address = await factory_client.predict_deposit_address(
                endpoint, invoice_salt=invoice_salt, destination_address=destination_address
            )
            balance_calls = [
                self.multicall3_codec.encode_native_balance_call(deposit_address)
                if asset.token_address is None
                else self.multicall3_codec.encode_token_balance_call(
                    asset.token_address, holder_address=deposit_address
                )
                for asset in chain.assets
            ]
            return deposit_address, await endpoint.aggregate3(balance_calls, block_hash=None)

        deposit_address, balance_results = await self.wiring.rpc_clients[chain.key].call_with_failover(
            predict_and_read_balances
        )
        balances = [
            RecoveredDepositBalance(
                asset_symbol=asset.symbol,
                token_address=asset.token_address,
                decimals=asset.decimals,
                balance_base_units=self.decode_balance(result),
            )
            for asset, result in zip(chain.assets, balance_results, strict=True)
        ]
        # Only tokens holding money: a listed token that fails its transfer reverts the whole sweep;
        # the native balance always goes with it.
        sweep_token_addresses = [
            balance.token_address
            for balance in balances
            if balance.token_address is not None and (balance.balance_base_units or 0) > 0
        ]
        return RecoveredDeposit(
            invoice_id=invoice_id,
            chain_key=chain.key,
            factory_address=factory_client.factory_address,
            destination_address=destination_address,
            deposit_address=deposit_address,
            logged_deposit_address=to_checksum_address(logged_deposit_address) if logged_deposit_address else None,
            balances=balances,
            invoice_salt=invoice_salt,
            sweep_token_addresses=sweep_token_addresses,
            sweep_call_data=factory_client.encode_sweep_call(
                invoice_salt=invoice_salt,
                destination_address=destination_address,
                token_addresses=sweep_token_addresses,
            ),
        )

    def decode_balance(self, result: Multicall3Result) -> int | None:
        return (
            self.multicall3_codec.decode_uint256(result.return_data)
            if result.succeeded and len(result.return_data) == 32
            else None
        )
