from http import HTTPStatus

from fastapi import HTTPException

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    ChainListResponse,
    EVMChainConfiguration,
    MoneroChainConfiguration,
)


class ChainsService:
    """The registry of enabled chains, read once per process from backend/chains.toml."""

    def __init__(self, *, chains: list[ChainConfiguration]) -> None:
        self.chain_facts_service = ChainFactsService()
        self.chain_presenter = ChainPresenter()
        self.chains_by_key = {chain.key: chain for chain in chains}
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
        chain = self.chains_by_key.get(chain_key)
        if chain is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        return chain

    def get_evm_chain(self, chain_key: str) -> EVMChainConfiguration:
        """The chain, which must be an EVM one: the sweep, refund, treasury and recovery paths exist on no other kind."""
        chain = self.get_chain(chain_key)
        match chain:
            case EVMChainConfiguration():
                return chain
            case MoneroChainConfiguration():
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED)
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
        asset = self.chain_facts_service.find_asset(self.get_chain(chain_key), symbol=symbol)
        if asset is None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)
        return asset

    def present_chain_list_response(self) -> ChainListResponse:
        """The chains a new invoice can go to (``takes_invoices``: an EVM chain with a deposit factory deployed, and
        every Monero chain, for accounts with a Monero wallet on it), in ``PAY_ENABLED_CHAINS`` order, so the first EVM
        one is the one `/`'s public invoices use."""
        return ChainListResponse(
            items=[
                self.chain_presenter.present_listed_chain(chain)
                for chain in self.chains
                if self.chain_facts_service.takes_invoices(chain)
            ],
            next_cursor=None,
        )
