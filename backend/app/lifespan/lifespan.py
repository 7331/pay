import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.lifespan.api_resources_opener import ApiResourcesOpener
from app.lifespan.process_loop_runner import ProcessLoopRunner
from app.lifespan.resources import ApiLifespanState, ApiResources
from app.models import ApplicationStarted, ApplicationStopped
from app.payments.account_events.stream_service import POLL_INTERVAL_SECONDS
from app.payments.account_webhooks.delivery_service import DELIVERY_INTERVAL_SECONDS
from app.payments.chain_watcher.ip_api_key_alert_service import IP_API_KEY_CHECK_INTERVAL_SECONDS
from app.payments.chain_watcher.watcher_liveness_service import WATCHER_LIVENESS_CHECK_INTERVAL_SECONDS
from app.shared.logging import EventLogger

logger = EventLogger(__name__)


class ApiLifespan:
    """ASGI lifespan of the API process: open its resources, serve, close them.

    It migrates nothing: the deploy runs ``alembic upgrade head`` first and ``ApiResourcesOpener`` refuses a schema
    behind head. Request-scoped services come from each domain's ``dependencies.py``. While it serves, the API's own
    loops run beside the requests (``run_api_loops``: the watcher liveness check, webhook delivery and the account event
    streams' shared poller) and are cancelled on shutdown.
    """

    async def run_api_loops(self, resources: ApiResources) -> None:
        """The API process's background work, until cancelled: the watcher liveness and ip-api key checks once a minute,
        webhook delivery every 2 s, Discord message delivery beside it every 2 s and the account event streams' shared
        poller every 2 s while a stream is open."""
        process_loop_runner = ProcessLoopRunner()
        async with asyncio.TaskGroup() as task_group:
            task_group.create_task(
                process_loop_runner.run_reported_loop(
                    resources.account_event_stream_service.poll_subscribed_account_events,
                    loop_name="account_event_stream_poller",
                    interval_seconds=POLL_INTERVAL_SECONDS,
                )
            )
            task_group.create_task(
                process_loop_runner.run_reported_loop(
                    resources.watcher_liveness_service.check_watcher_heartbeats,
                    loop_name="watcher_liveness",
                    interval_seconds=WATCHER_LIVENESS_CHECK_INTERVAL_SECONDS,
                )
            )
            task_group.create_task(
                process_loop_runner.run_reported_loop(
                    resources.ip_api_key_alert_service.check_ip_api_key_rejection,
                    loop_name="ip_api_key_alert",
                    interval_seconds=IP_API_KEY_CHECK_INTERVAL_SECONDS,
                )
            )
            task_group.create_task(
                process_loop_runner.run_reported_loop(
                    resources.account_webhook_delivery_service.deliver_account_webhooks,
                    loop_name="account_webhook_delivery",
                    interval_seconds=DELIVERY_INTERVAL_SECONDS,
                )
            )
            task_group.create_task(
                process_loop_runner.run_reported_loop(
                    resources.account_webhook_delivery_service.deliver_account_discord_messages,
                    loop_name="account_discord_delivery",
                    interval_seconds=DELIVERY_INTERVAL_SECONDS,
                )
            )

    @asynccontextmanager
    async def run_lifespan(self, _application: FastAPI) -> AsyncGenerator[ApiLifespanState]:
        async with ApiResourcesOpener().open_api_resources() as resources:
            api_loops_task = asyncio.create_task(self.run_api_loops(resources))
            logger.emit(ApplicationStarted())
            try:
                yield {"resources": resources}
            finally:
                api_loops_task.cancel()
                with suppress(asyncio.CancelledError):
                    await api_loops_task
        logger.emit(ApplicationStopped())
