from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    ChainListResponse,
    EvmChainConfiguration,
    MoneroChainConfiguration,
)
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode


class ChainsService:
    """The registry of enabled chains, read once per process from backend/chains.toml."""

    def __init__(self, *, chains: list[ChainConfiguration]) -> None:
        self.chain_facts_service = ChainFactsService()
        self.chain_presenter = ChainPresenter()
        self.chains_by_key = {chain.key: chain for chain in chains}
        self.chains = list(self.chains_by_key.values())
        self.evm_chains: list[EvmChainConfiguration] = []
        self.monero_chains: list[MoneroChainConfiguration] = []
        for chain in self.chains:
            match chain:
                case EvmChainConfiguration():
                    self.evm_chains.append(chain)
                case MoneroChainConfiguration():
                    self.monero_chains.append(chain)

    def get_chain(self, chain_key: str) -> ChainConfiguration:
        chain = self.chains_by_key.get(chain_key)
        if chain is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.CHAIN_NOT_ENABLED, message=f"chain {chain_key!r} is not enabled here"
            )
        return chain

    def get_evm_chain(self, chain_key: str) -> EvmChainConfiguration:
        """The chain, which must be an EVM one: the sweep, refund, treasury and recovery paths exist on no other kind."""
        chain = self.get_chain(chain_key)
        match chain:
            case EvmChainConfiguration():
                return chain
            case MoneroChainConfiguration():
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.CHAIN_KIND_NOT_SUPPORTED,
                    message=f"{chain_key} is a Monero chain, which has no deposit contract, sweeps, refunds, operator keys or "
                    "treasury",
                )
            case _:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.CHAIN_KIND_NOT_SUPPORTED, message=f"{chain_key} is not an EVM chain"
                )

    def get_monero_chain(self, chain_key: str) -> MoneroChainConfiguration:
        """The chain, which must be a Monero one: wallets, subaddresses and view keys exist on no other kind."""
        chain = self.get_chain(chain_key)
        match chain:
            case MoneroChainConfiguration():
                return chain
            case _:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.CHAIN_KIND_NOT_SUPPORTED, message=f"{chain_key} is not a Monero chain"
                )

    def get_asset(self, chain_key: str, *, symbol: str) -> AssetConfiguration:
        asset = self.chain_facts_service.find_asset(self.get_chain(chain_key), symbol=symbol)
        if asset is None:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.ASSET_NOT_SUPPORTED, message=f"asset {symbol!r} is not configured on {chain_key}"
            )
        return asset

    def present_chain_list_response(self) -> ChainListResponse:
        """The chains a new invoice can go to (``takes_invoices``: an EVM chain with a deposit factory deployed, and
        every Monero chain, for accounts with a Monero wallet on it), in ``PAY_ENABLED_CHAINS`` order, so the first EVM
        one is the one `/`'s public invoices use (InvoiceService.find_first_invoiceable_chain)."""
        return ChainListResponse(
            items=[
                self.chain_presenter.present_listed_chain(chain)
                for chain in self.chains
                if self.chain_facts_service.takes_invoices(chain)
            ],
            next_cursor=None,
        )
