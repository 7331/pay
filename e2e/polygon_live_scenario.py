"""One scenario of the live Polygon run and what it costs up front."""

from collections.abc import Awaitable, Callable
from decimal import Decimal

from pydantic import BaseModel


class PolygonLiveScenario(BaseModel):
    # As the command line, the log and the summary name it.
    name: str
    run: Callable[[], Awaitable[dict[str, object]]]
    # POL the payer spends on it, gas included.
    payer_pol: Decimal
    # The float refunds on its invoice: made with the operator account's token, left out without it.
    needs_operator_account: bool = False
    # Tokens the payer gets from the operator up front (the operator key is the watcher's signer: no mid-run sends).
    payer_tokens: dict[str, str] = {}
    # Tokens the operator's float pays out itself during the scenario (on top of ``payer_tokens``), checked before the
    # run.
    float_payout_tokens: dict[str, str] = {}
