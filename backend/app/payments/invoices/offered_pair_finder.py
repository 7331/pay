from http import HTTPStatus

from fastapi import HTTPException

from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.enums import InvoiceErrorCode


class OfferedPairFinder:
    """Finds the (chain, asset) pair a payer picked among those an invoice or a quantity link offers."""

    def find_offered_pair(
        self, offered_assets_by_chain: dict[str, list[str]], *, chain_key: str | None, asset_symbol: str
    ) -> tuple[str, str]:
        """The one (chain key, asset symbol) the request names among the offered pairs. The coin matches
        case-insensitively; ``chain_key`` may be left out only when the coin is offered on one chain."""
        if chain_key is not None and chain_key not in offered_assets_by_chain:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.CHAIN_NOT_ENABLED)
        candidates = self.list_matching_pairs(offered_assets_by_chain, chain_key=chain_key, asset_symbol=asset_symbol)
        if not candidates:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.ASSET_NOT_SUPPORTED)
        if len(candidates) > 1:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CHAIN_REQUIRED)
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
