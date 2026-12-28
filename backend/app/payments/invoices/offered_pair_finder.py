from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode


class OfferedPairFinder:
    """Finds the (chain, asset) pair a payer picked among those an invoice or a quantity link offers."""

    def find_offered_pair(
        self, offered_assets_by_chain: dict[str, list[str]], *, chain_key: str | None, asset_symbol: str
    ) -> tuple[str, str]:
        """The one (chain key, asset symbol) the request names among the offered pairs. The coin matches
        case-insensitively; ``chain_key`` may be left out only when the coin is offered on one chain."""
        if chain_key is not None and chain_key not in offered_assets_by_chain:
            raise ApiRefusalBuilder().build(ApiErrorCode.VALIDATION_ERROR, message="chain_id: not one offered here")
        candidates = self.list_matching_pairs(offered_assets_by_chain, chain_key=chain_key, asset_symbol=asset_symbol)
        if not candidates:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="asset_symbol: not one accepted here"
            )
        if len(candidates) > 1:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message="chain_id: this coin is offered on several networks; say which one",
            )
        return candidates[0]

    def list_matching_pairs(
        self, offered_assets_by_chain: dict[str, list[str]], *, chain_key: str | None, asset_symbol: str
    ) -> list[tuple[str, str]]:
        """Every offered pair of the coin, on ``chain_key`` when it is given, in the maker's order."""
        return [
            (offered_chain_key, offered_symbol)
            for offered_chain_key, offered_symbols in offered_assets_by_chain.items()
            if chain_key is None or offered_chain_key == chain_key
            for offered_symbol in offered_symbols
            if offered_symbol.casefold() == asset_symbol.casefold()
        ]
