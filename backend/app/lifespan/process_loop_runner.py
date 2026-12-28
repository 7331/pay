import asyncio
from collections.abc import Awaitable, Callable

import structlog

logger = structlog.get_logger(__name__)

# What a loop runs, its name in the log and the seconds between two passes.
type ProcessLoop = tuple[Callable[[], Awaitable[bool | None]], str, float]


class ProcessLoopRunner:
    """Runs a process's endless loops."""

    async def run_process_loops(self, process_loops: list[ProcessLoop]) -> None:
        """All of them side by side, until cancelled."""
        async with asyncio.TaskGroup() as task_group:
            for run_pass, loop_name, interval_seconds in process_loops:
                task_group.create_task(
                    self.run_process_loop(run_pass, loop_name=loop_name, interval_seconds=interval_seconds)
                )

    async def run_process_loop(
        self, run_pass: Callable[[], Awaitable[bool | None]], *, loop_name: str, interval_seconds: float
    ) -> None:
        """Run ``run_pass`` until cancelled, sleeping ``interval_seconds`` after each pass, except after a pass that
        returns False: more work is waiting, so the next starts at once. A pass that raises is logged; the loop goes on."""
        try:
            while True:
                # Broad on purpose: the loop is the process's only runner of this pass, so no failure may end it.
                try:
                    more_work_waiting = await run_pass() is False
                except Exception:
                    logger.warning("A process loop pass failed; the loop goes on", loop_name=loop_name, exc_info=True)
                    more_work_waiting = False
                if not more_work_waiting:
                    await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            raise
        except BaseException:
            logger.exception("A process loop died", loop_name=loop_name)
            raise
