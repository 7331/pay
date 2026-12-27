from app.payments.chains.accuracy_percent_formatter import AccuracyPercentFormatter
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.invoice_payment_terms import DEFAULT_ACCURACY_PERCENT, DEFAULT_INVOICE_LIFETIME_SECONDS
from app.payments.chains.models import (
    AssetConfiguration,
    ChainAsset,
    ChainConfiguration,
    InvoiceChain,
    ListedChainResponse,
    MoneroChainConfiguration,
)


class ChainPresenter:
    """Builds the chain and asset objects the API answers with, from their configuration."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.accuracy_percent_formatter = AccuracyPercentFormatter()

    def present_asset(self, asset: AssetConfiguration) -> ChainAsset:
        return ChainAsset(
            symbol=asset.symbol, name=asset.name, decimals=asset.decimals, token_address=asset.token_address
        )

    def present_chain(self, chain: ChainConfiguration) -> InvoiceChain:
        match chain:
            case MoneroChainConfiguration():
                confirmations_final = chain.confirmations_final
            case _:
                confirmations_final = None
        return InvoiceChain(
            key=chain.key,
            name=chain.name,
            kind=chain.kind,
            chain_id=self.chain_facts_service.find_evm_chain_id(chain),
            explorer_url=chain.explorer_url,
            expected_finality_seconds=self.chain_facts_service.get_payer_finality_seconds(chain),
            confirmations_final=confirmations_final,
        )

    def present_listed_chain(self, chain: ChainConfiguration) -> ListedChainResponse:
        invoice_chain = self.present_chain(chain)
        return ListedChainResponse(
            key=invoice_chain.key,
            name=invoice_chain.name,
            kind=invoice_chain.kind,
            chain_id=invoice_chain.chain_id,
            explorer_url=invoice_chain.explorer_url,
            expected_finality_seconds=invoice_chain.expected_finality_seconds,
            confirmations_final=invoice_chain.confirmations_final,
            assets=[self.present_asset(asset) for asset in chain.assets],
            default_accepted_assets=self.chain_facts_service.list_default_accepted_asset_symbols(chain),
            default_invoice_lifetime_seconds=DEFAULT_INVOICE_LIFETIME_SECONDS,
            default_accuracy_percent=self.accuracy_percent_formatter.format_percent(DEFAULT_ACCURACY_PERCENT),
        )
