import asyncio
from collections.abc import Iterable, Mapping
from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException

from app.payments.chains.chain_facts_service import find_asset, list_default_accepted_asset_symbols, takes_invoices
from app.payments.chains.configuration import DEFAULT_ACCURACY_PERCENT, DEFAULT_INVOICE_LIFETIME_SECONDS
from app.payments.chains.enums import ChainErrorCode, ChainStatus
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.models import (
    AssetConfiguration,
    ChainAsset,
    ChainConfiguration,
    ChainListResponse,
    EVMChainConfiguration,
    InvoiceChain,
    ListedChainResponse,
    MoneroChainConfiguration,
)
from app.shared.configuration import COIN_LOGOS_PATH_PREFIX
from app.shared.decimal_amount_formatter import format_decimal_text


def convert_to_base_units(asset: AssetConfiguration, *, amount: Decimal) -> int:
    """An amount in token units (as chains.toml writes them) in base units."""
    return int(amount.scaleb(asset.decimals))


def get_minimum_sweep_base_units(asset: AssetConfiguration) -> int:
    return int(asset.minimum_sweep_amount.scaleb(asset.decimals))


def select_sweepable_balances(
    balances_by_symbol: Mapping[str, int | None], *, assets: Iterable[AssetConfiguration]
) -> dict[str, int]:
    """The balances worth a sweep: at least their coin's minimum. A coin that could not be read is left out."""
    return {
        asset.symbol: balance
        for asset in assets
        if (balance := balances_by_symbol.get(asset.symbol)) is not None
        and balance >= get_minimum_sweep_base_units(asset)
    }


def present_asset(asset: AssetConfiguration, *, public_base_url: str) -> ChainAsset:
    return ChainAsset(
        symbol=asset.symbol,
        name=asset.name,
        decimals=asset.decimals,
        token_address=asset.token_address,
        logo_url=f"{public_base_url}{COIN_LOGOS_PATH_PREFIX}{asset.coingecko_id}" if asset.coingecko_id else None,
    )


def present_chain(chain: ChainConfiguration) -> InvoiceChain:
    match chain:
        case EVMChainConfiguration():
            evm_chain_id = chain.chain_id
            expected_finality_seconds = chain.expected_finality_seconds
            required_confirmations = None
        case MoneroChainConfiguration():
            evm_chain_id = None
            # Monero's target block time: 2 minutes.
            expected_finality_seconds = chain.confirmations_final * 120
            required_confirmations = chain.confirmations_final
        case _:
            raise NotImplementedError
    return InvoiceChain(
        id=chain.key,
        name=chain.name,
        kind=chain.kind,
        evm_chain_id=evm_chain_id,
        explorer_url=chain.explorer_url,
        expected_finality_seconds=expected_finality_seconds,
        required_confirmations=required_confirmations,
    )


def present_listed_chain(
    chain: ChainConfiguration, *, status: ChainStatus | None, public_base_url: str
) -> ListedChainResponse:
    presented = present_chain(chain)
    return ListedChainResponse(
        id=presented.id,
        name=presented.name,
        kind=presented.kind,
        evm_chain_id=presented.evm_chain_id,
        explorer_url=presented.explorer_url,
        expected_finality_seconds=presented.expected_finality_seconds,
        required_confirmations=presented.required_confirmations,
        status=status,
        assets=[present_asset(asset, public_base_url=public_base_url) for asset in chain.assets],
        default_accepted_assets=list_default_accepted_asset_symbols(chain),
        default_invoice_lifetime_seconds=DEFAULT_INVOICE_LIFETIME_SECONDS,
        default_underpayment_tolerance_percent=format_decimal_text(DEFAULT_ACCURACY_PERCENT),
    )


class ChainsService:
    """The registry of enabled chains, read once per process from backend/chains.toml, and beside them the ones that are
    switched off, whose old invoices still show their coin and amounts."""

    def __init__(self, *, chains: list[ChainConfiguration], switched_off_chains: list[ChainConfiguration]) -> None:
        self.chains_by_key = {chain.key: chain for chain in chains}
        self.switched_off_chains_by_key = {chain.key: chain for chain in switched_off_chains}
        self.chains = list(self.chains_by_key.values())
        self.evm_chains: list[EVMChainConfiguration] = []
        self.monero_chains: list[MoneroChainConfiguration] = []
        for chain in self.chains:
            match chain:
                case EVMChainConfiguration():
                    self.evm_chains.append(chain)
                case MoneroChainConfiguration():
                    self.monero_chains.append(chain)

    def get_chain(self, chain_key: str) -> ChainConfiguration:
        if (chain := self.chains_by_key.get(chain_key)) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        return chain

    def find_chain_to_show(self, chain_key: str) -> ChainConfiguration | None:
        """The chain's facts even while it is switched off, for showing what was made on it and nothing else; None once
        chains.toml no longer has it."""
        return self.chains_by_key.get(chain_key) or self.switched_off_chains_by_key.get(chain_key)

    def get_evm_chain(self, chain_key: str) -> EVMChainConfiguration:
        """The chain, which must be an EVM one: the sweep, refund, treasury and recovery paths exist on no other kind."""
        chain = self.get_chain(chain_key)
        match chain:
            case EVMChainConfiguration():
                return chain
            case _:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)

    def get_monero_chain(self, chain_key: str) -> MoneroChainConfiguration:
        """The chain, which must be a Monero one: wallets, subaddresses and view keys exist on no other kind."""
        chain = self.get_chain(chain_key)
        match chain:
            case MoneroChainConfiguration():
                return chain
            case _:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)

    def get_asset(self, chain_key: str, *, symbol: str) -> AssetConfiguration:
        if (asset := find_asset(self.get_chain(chain_key), symbol=symbol)) is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)
        return asset

    def list_coingecko_ids(self) -> set[str]:
        """Those of switched-off chains too: their old invoices still show their coin."""
        return {
            asset.coingecko_id
            for chain in (*self.chains, *self.switched_off_chains_by_key.values())
            for asset in chain.assets
            if asset.coingecko_id is not None
        }

    async def present_chain_list_response(
        self, *, heartbeat_service: WatcherHeartbeatService, public_base_url: str
    ) -> ChainListResponse:
        """The chains a new invoice can go to (``takes_invoices``: an EVM chain with a deposit factory deployed, and
        every Monero chain, for accounts with a Monero wallet on it), in ``PAY_ENABLED_CHAINS`` order, so the first EVM
        one is the one `/`'s public invoices use."""
        async with asyncio.TaskGroup() as task_group:
            listed_chains = [
                (chain, task_group.create_task(heartbeat_service.find_chain_status(chain.key)))
                for chain in self.chains
                if takes_invoices(chain)
            ]
        return ChainListResponse(
            items=[
                present_listed_chain(chain, status=status_read.result(), public_base_url=public_base_url)
                for chain, status_read in listed_chains
            ],
            next_cursor=None,
        )
