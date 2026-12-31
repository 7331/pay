"""The watcher process: ``python -m app.watcher``."""

import asyncio
import contextlib
import signal

import uvloop

from app.lifespan.watcher_lifespan import run_watcher_process
from app.shared.configuration import LoggingSettings
from app.shared.logging_configurator import configure_logging


async def run_until_terminated() -> None:
    """Runs the watcher until ``docker stop`` sends SIGTERM, so it ends through its cleanup and not by a SIGKILL.
    Linux ignores that signal for PID 1 unless the process handles it
    (https://docs.docker.com/reference/cli/docker/container/run/), so it has a handler of its own. A settlement step
    that is cancelled commits or rolls back whole."""
    watcher_task = asyncio.create_task(run_watcher_process())
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, watcher_task.cancel)
    with contextlib.suppress(asyncio.CancelledError):
        await watcher_task


if __name__ == "__main__":
    configure_logging(LoggingSettings().log_level)
    uvloop.run(run_until_terminated())
