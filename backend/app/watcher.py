"""The watcher process: ``python -m app.watcher`` (PLAN.md section 5)."""

import asyncio
import contextlib
import signal

import uvloop

from app.config import LoggingSettings
from app.lifespan.watcher_lifespan import WatcherLifespan
from app.shared.logging_configurator import LoggingConfigurator


class WatcherProcess:
    """The process the watcher container runs as PID 1."""

    async def run_until_terminated(self) -> None:
        """Runs the watcher until ``docker stop`` sends SIGTERM, so it ends through its cleanup and not by a SIGKILL.
        Linux ignores that signal for PID 1 unless the process handles it
        (https://docs.docker.com/reference/cli/docker/container/run/), so it has a handler of its own. A settlement step
        that is cancelled commits or rolls back whole."""
        watcher_task = asyncio.create_task(WatcherLifespan().run_watcher_process())
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, watcher_task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await watcher_task


if __name__ == "__main__":
    LoggingConfigurator().configure_logging(LoggingSettings().log_level)
    uvloop.run(WatcherProcess().run_until_terminated())
