import asyncio
from collections.abc import Awaitable, Callable

from app.models import ProcessLoopPassFailed, ProcessLoopStopped
from app.shared.logging import EventLogger

logger = EventLogger(__name__)


class ProcessLoopRunner:
    """Runs a process's endless loops."""

    async def run_process_loop(
        self, run_pass: Callable[[], Awaitable[bool | None]], *, loop_name: str, interval_seconds: float
    ) -> None:
        """Run ``run_pass`` until cancelled, sleeping ``interval_seconds`` after each pass, except after a pass that
        returns False: more work is waiting, so the next starts at once. A pass that raises is logged; the loop goes on."""
        while True:
            # Broad on purpose: the loop is the process's only runner of this pass, so no failure may end it.
            try:
                more_work_waiting = await run_pass() is False
            except Exception:
                logger.exception(ProcessLoopPassFailed(loop_name=loop_name))
                more_work_waiting = False
            if not more_work_waiting:
                await asyncio.sleep(interval_seconds)

    async def run_reported_loop(
        self, run_pass: Callable[[], Awaitable[bool | None]], *, loop_name: str, interval_seconds: float
    ) -> None:
        """``run_process_loop``, logging the moment it dies."""
        try:
            await self.run_process_loop(run_pass, loop_name=loop_name, interval_seconds=interval_seconds)
        except asyncio.CancelledError:
            raise
        except BaseException:
            logger.exception(ProcessLoopStopped(loop_name=loop_name))
            raise
