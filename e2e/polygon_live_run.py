"""What a live Polygon run is made of."""

from flow_checks import FlowChecks
import httpx
from live_database import LiveDatabase
from live_flow_log import LiveFlowLog
from live_flow_settings import PolygonLiveSettings
from polygon_live_accounts import PolygonLiveAccounts
from polygon_live_chain import PolygonLiveChain
from polygon_live_funds import PolygonLiveFunds
from polygon_live_gateway import PolygonLiveGateway
from polygon_live_operator import PolygonLiveOperator


class PolygonLiveRun:
    """One HTTP client, database and set of accounts, shared by the commands and every scenario. Building it sends and
    reads nothing."""

    def __init__(self, settings: PolygonLiveSettings) -> None:
        self.settings = settings
        self.checks = FlowChecks()
        self.log = LiveFlowLog(shows_time=True)
        self.accounts = PolygonLiveAccounts(settings.operator_private_key.get_secret_value())
        self.database = LiveDatabase(settings.database_url.get_secret_value())
        self.http_client = httpx.AsyncClient(timeout=30, headers={"user-agent": "pay-7331-live-e2e"})
        self.chain = PolygonLiveChain(self.http_client)
        self.gateway = PolygonLiveGateway(settings, accounts=self.accounts, http_client=self.http_client)
        self.operator = PolygonLiveOperator(
            self.accounts.operator, chain=self.chain, database=self.database, log=self.log
        )
        self.funds = PolygonLiveFunds(
            self.accounts,
            chain=self.chain,
            operator=self.operator,
            minimum_refund_usd=settings.minimum_refund_usd,
            log=self.log,
        )
