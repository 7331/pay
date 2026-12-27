from app.shared.errors import InvalidInputError


class OfferedPairFinder:
    """Finds the (chain, asset) pair a payer picked among those an invoice or a quantity link offers."""

    def find_offered_pair(
        self, offered_assets_by_chain: dict[str, list[str]], *, chain_key: str | None, asset_symbol: str
    ) -> tuple[str, str]:
        """The one (chain key, asset symbol) the request names among the offered pairs. The coin matches
        case-insensitively; ``chain_key`` may be left out only when the coin is offered on one chain."""
        if chain_key is not None and chain_key not in offered_assets_by_chain:
            raise InvalidInputError("chain: not one offered here")
        candidates = [
            (offered_chain_key, offered_symbol)
            for offered_chain_key, offered_symbols in offered_assets_by_chain.items()
            if chain_key is None or offered_chain_key == chain_key
            for offered_symbol in offered_symbols
            if offered_symbol.casefold() == asset_symbol.casefold()
        ]
        if not candidates:
            raise InvalidInputError("asset: not one accepted here")
        if len(candidates) > 1:
            raise InvalidInputError("chain: this coin is offered on several networks; say which one")
        return candidates[0]
