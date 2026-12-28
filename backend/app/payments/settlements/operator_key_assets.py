from app.infrastructure.evm_rpc_api.models import Multicall3Call
from app.infrastructure.evm_rpc_api.multicall3_codec import Multicall3Codec
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration


class OperatorKeyAssetsService:
    """The assets an operator key look reads (``operator_key_maintenance_service.py``) and the call that reads a
    holder's balance in one."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.multicall3_codec = Multicall3Codec()

    def build_balance_call(self, asset: AssetConfiguration, *, holder_address: str) -> Multicall3Call:
        if asset.token_address is None:
            return self.multicall3_codec.encode_native_balance_call(holder_address)
        return self.multicall3_codec.encode_token_balance_call(asset.token_address, holder_address=holder_address)

    def list_top_up_assets(self, chain: EVMChainConfiguration) -> list[AssetConfiguration]:
        """The native coin (gas) and every asset a top-up rule names, in the chain's order."""
        symbols = {
            self.chain_facts_service.get_native_asset(chain).symbol,
            *(rule.asset_symbol for rule in chain.treasury.top_up_rules),
        }
        return [asset for asset in chain.assets if asset.symbol in symbols]
