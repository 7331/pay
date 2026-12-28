import asyncio

from starlette.exceptions import HTTPException

from app.payments.price_quotes.models import ChainPrices
from app.payments.price_quotes.service import PriceQuoteService
from app.shared.api_refusal_reader import ApiRefusalReader
from app.shared.enums import ApiErrorCode


class ChainPricesReader:
    """Reads the prices an invoice or a quantity link is estimated with. Every chain is priced on its own: one chain's
    feeds being stale, its sequencer down or its RPC away leaves that chain's options without an amount and the other
    chains' untouched."""

    def __init__(self, price_quote_service: PriceQuoteService) -> None:
        self.price_quote_service = price_quote_service

    async def find_chain_prices(self, chain_key: str) -> ChainPrices | None:
        """None when the chain's feeds do not answer (stale, sequencer down, unreachable)."""
        try:
            return await self.price_quote_service.read_chain_prices(chain_key)
        except HTTPException as refusal:
            if ApiRefusalReader().read_api_refusal(refusal).code is not ApiErrorCode.PRICE_UNAVAILABLE:
                raise
            return None

    async def find_prices_by_chain(self, chain_keys: list[str]) -> dict[str, ChainPrices]:
        """The chains whose prices could be read, each read on its own and at the same time."""
        # A TaskGroup, not gather: a read that raises cancels the others rather than leaving them running unwatched.
        async with asyncio.TaskGroup() as price_task_group:
            price_tasks = [price_task_group.create_task(self.find_chain_prices(chain_key)) for chain_key in chain_keys]
        readings = [price_task.result() for price_task in price_tasks]
        return {chain_key: prices for chain_key, prices in zip(chain_keys, readings, strict=True) if prices is not None}
