"""An EVM invoice's deposit: the salt behind it, the destination it pays, the address the factory predicts for both, what
it holds, and how to find it again when Postgres is lost."""

from collections.abc import Awaitable, Callable
import hmac
from http import HTTPStatus
import re

from eth_utils import is_address, to_checksum_address
from fastapi import HTTPException
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import Multicall3Call, Multicall3Result
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.enums import InvoiceErrorCode
from app.payments.invoices.models import InvoicePaymentTarget, RecoveredDeposit, RecoveredDepositBalance
from app.payments.invoices.wiring import InvoiceWiring
from app.shared.enums import RequestErrorCode

INVOICE_ID_PATTERN = r"inv_[0-9A-Za-z]+"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


class EVMDepositService:
    """Built on the process's invoice wiring alone: chains, their RPC clients and factories, and the seed."""

    def __init__(self, wiring: InvoiceWiring) -> None:
        self.wiring = wiring
        self.multicall3_codec = Multicall3Codec()

    def derive_invoice_salt(self, invoice_id: str) -> bytes:
        """The invoice's 32-byte CREATE2 salt, an HMAC of its id under ``PAY_INVOICE_SALT_SEED``, so the seed gives it back
        when Postgres is lost. Keep a salt secret: anyone who has it can sweep that deposit before the watcher has counted
        the money, though only to its own destination."""
        seed = bytes.fromhex(self.wiring.invoice_settings.invoice_salt_seed.get_secret_value())
        return hmac.digest(seed, invoice_id.encode("ascii"), "sha256")

    async def read_from_chain[ReadT](
        self, read: Callable[[EVMRPCEndpoint], Awaitable[ReadT]], *, chain: EVMChainConfiguration
    ) -> ReadT:
        """The read on the first of the chain's nodes that answers; 503 ``service_unavailable`` when none does."""
        try:
            return await self.wiring.rpc_clients[chain.key].call_with_failover(read)
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.SERVICE_UNAVAILABLE
            ) from error

    async def check_destination(
        self,
        destination_address: str,
        *,
        chains: list[EVMChainConfiguration],
        allow_contract_destination: bool,
        defaulted_chains: bool,
        session: AsyncSession,
    ) -> tuple[str, list[EVMChainConfiguration]]:
        """The checksummed destination and the offered chains it passed on. It is never zero, a factory or one of the
        gateway's own deposits, and has no code on any chain unless allowed. A chain that cannot be reached is left out
        when the gateway filled the chains in (``defaulted_chains``) and another passed; otherwise it fails the
        whole creation."""
        if not is_address(destination_address):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.DESTINATION_REQUIRED)
        address = to_checksum_address(destination_address)
        if address == ZERO_ADDRESS or any(address == chain.factory_address for chain in chains):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.DESTINATION_NOT_PAYABLE)
        if await self.wiring.gateway_deposit_address_check(session).is_gateway_deposit_address(address):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.DESTINATION_IS_DEPOSIT_ADDRESS
            )
        if allow_contract_destination:
            return address, chains
        passed_chains: list[EVMChainConfiguration] = []
        unreachable: HTTPException | None = None
        for chain in chains:
            try:
                with_code = await self.read_from_chain(
                    lambda endpoint: endpoint.read_addresses_with_code([address]), chain=chain
                )
            except HTTPException as error:
                if not defaulted_chains:
                    raise
                unreachable = error
                continue
            if with_code:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.DESTINATION_IS_CONTRACT)
            passed_chains.append(chain)
        if not passed_chains and unreachable is not None:
            raise unreachable
        return address, passed_chains

    async def predict_deposit(
        self, destination_address: str, *, chain: EVMChainConfiguration, invoice_salt: bytes
    ) -> InvoicePaymentTarget:
        """The deposit clone the chain's factory predicts for the checked destination under the invoice's salt."""
        factory_client = self.wiring.factory_clients[chain.key]

        async def predict_deposit_on(endpoint: EVMRPCEndpoint) -> InvoicePaymentTarget:
            return InvoicePaymentTarget(
                deposit_address=await factory_client.predict_deposit_address(
                    endpoint, invoice_salt=invoice_salt, destination_address=destination_address
                ),
                destination_address=destination_address,
                latest_block_number=(await endpoint.read_block_heads()).latest.number,
            )

        return await self.read_from_chain(predict_deposit_on, chain=chain)

    # What a deposit holds

    def encode_balance_calls(self, deposit_address: str, *, chain: EVMChainConfiguration) -> list[Multicall3Call]:
        """One balance call per coin of the chain, in ``chain.assets`` order."""
        return [
            self.multicall3_codec.encode_native_balance_call(deposit_address)
            if asset.token_address is None
            else self.multicall3_codec.encode_token_balance_call(asset.token_address, holder_address=deposit_address)
            for asset in chain.assets
        ]

    def read_balance(self, result: Multicall3Result) -> int:
        """A balance call's answer; a failed call (a token without code on this fork, say) reads as nothing held."""
        return self.multicall3_codec.decode_uint256(result.return_data) if result.succeeded else 0

    async def holds_sweepable_balance(self, deposit_address: str, *, chain: EVMChainConfiguration) -> bool:
        """Whether the deposit holds, at ``latest``, at least the minimum sweep of any coin of its chain, so money mined
        since the watcher's last pass counts too."""
        balance_calls = self.encode_balance_calls(deposit_address, chain=chain)
        results = await self.read_from_chain(
            lambda endpoint: endpoint.aggregate3(balance_calls, block_hash=None), chain=chain
        )
        return any(
            result.succeeded and self.read_balance(result) >= AssetFactsService().get_minimum_sweep_base_units(asset)
            for asset, result in zip(chain.assets, results, strict=True)
        )

    async def recover_deposit(
        self, invoice_id: str, *, destination_address: str, chain_key: str, logged_deposit_address: str | None = None
    ) -> RecoveredDeposit:
        """``recover-deposit``: a deposit found again when Postgres is lost, from the invoice id and the seed, with its
        balances. It sends nothing and needs no database."""
        if not re.fullmatch(INVOICE_ID_PATTERN, invoice_id):
            raise ValueError("invoice id: inv_ followed by letters and digits")
        if not is_address(destination_address):
            raise ValueError("destination: a 0x address is required")
        destination_address = to_checksum_address(destination_address)
        chain = self.wiring.chains_service.get_evm_chain(chain_key)
        if (factory_client := self.wiring.factory_clients.get(chain.key)) is None:
            raise ValueError(f"no deposit factory is configured on {chain.key}")
        invoice_salt = self.derive_invoice_salt(invoice_id)

        async def predict_and_read_balances(endpoint: EVMRPCEndpoint) -> tuple[str, list[Multicall3Result]]:
            deposit_address = await factory_client.predict_deposit_address(
                endpoint, invoice_salt=invoice_salt, destination_address=destination_address
            )
            balance_calls = self.encode_balance_calls(deposit_address, chain=chain)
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
