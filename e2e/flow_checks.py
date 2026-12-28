"""How an e2e check fails and how a scenario waits. Needs nothing but the standard library, so the live flows can use it
in the production image too."""

import asyncio
from collections.abc import Awaitable, Callable
import time


class FlowChecks:
    """What a scenario demands of the gateway. A demand that is not met is an ``AssertionError`` with its message, as
    Playwright's ``expect`` raises one, and fails the scenario."""

    def require(self, condition: bool, *, message: str) -> None:
        if not condition:
            raise AssertionError(message)

    async def wait_until[T](
        self,
        read: Callable[[], Awaitable[T]],
        *,
        description: str,
        timeout_seconds: float,
        poll_interval_seconds: float = 2,
        condition: Callable[[T], bool] = bool,
    ) -> T:
        """Return the first reading that meets the condition. By default, wait for a truthy value."""
        deadline = time.monotonic() + timeout_seconds
        while not condition(value := await read()):
            self.require(time.monotonic() < deadline, message=f"no {description} in {timeout_seconds} s")
            await asyncio.sleep(poll_interval_seconds)
        return value
