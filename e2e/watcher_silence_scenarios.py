"""Browser scenario 9 (e2e/browser_flow.py): the operator hears about a watcher that stopped."""

import asyncio
import time

from flow_command import Scenarios
from fork_stack import ForkStack

# The API alerts after 120 s without a tick and checks once a minute: about three minutes, with slack.
WATCHER_SILENT_ALERT_TIMEOUT_SECONDS = 330
WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT = (
    "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' "
    "AND data->>'kind' = 'watcher_not_ticking' AND account_id IS NOT NULL"
)


class WatcherSilenceScenarios:
    """The API's own alert, the only one a stopped watcher cannot raise."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks

    def scenarios(self) -> Scenarios:
        return {"scenario_watcher_silence_alerts_the_operator": self.scenario_watcher_silence_alerts_the_operator}

    async def scenario_watcher_silence_alerts_the_operator(self) -> dict[str, object]:
        """With the watcher stopped, the API records one ``watcher_not_ticking`` operator alert on the operator's
        account (what its /activity streams); the watcher then starts again."""
        # An earlier scenario's watcher pause may already have raised it, and then this stop counts as the same problem.
        earlier_alert_count = await self.count_alerts()
        self.checks.require(
            earlier_alert_count == "0",
            message=f"{earlier_alert_count} watcher_not_ticking alerts before the watcher stopped",
        )
        started = time.monotonic()
        await self.stack.compose.run("stop", "watcher")
        try:
            while await self.count_alerts() == "0":
                self.checks.require(
                    time.monotonic() - started < WATCHER_SILENT_ALERT_TIMEOUT_SECONDS,
                    message="no watcher_not_ticking alert",
                )
                await asyncio.sleep(2)
        finally:
            await self.stack.compose.run("up", "-d", "--wait", "watcher")
        alert_count = await self.count_alerts()
        self.checks.require(alert_count == "1", message=f"{alert_count} watcher_not_ticking alerts recorded, not 1")
        alert_seconds = f"{time.monotonic() - started:.0f}"
        self.stack.log.write("watcher_not_ticking_alert_recorded", seconds=alert_seconds)
        return {"alert_seconds": alert_seconds}

    async def count_alerts(self) -> str:
        return (await self.stack.database.run_sql(WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT)).strip()
