"""Runs a command in this process's own network namespace, where nothing changes while it runs:

    unshare [--map-root-user] --net python e2e/quiet_network.py SOCKET_FOLDER PORT[,PORT...] COMMAND [ARGUMENT...]

Chromium drops every request under way when a network interface of the machine comes or goes (ERR_NETWORK_CHANGED), and
each container another e2e stack starts or stops is one. Here it sees a loopback and one idle interface (without a second
one ``navigator.onLine`` is false). The named ports of 127.0.0.1 lead to the host's (``PortForwarder``); nothing else is
reachable, but Docker still is, over its unix socket.
"""

import asyncio
from pathlib import Path
import signal
import sys

from port_forwarder import PortForwarder
import uvloop

INTERFACE_COMMANDS = (
    ("ip", "link", "set", "lo", "up"),
    ("ip", "link", "add", "quiet0", "type", "dummy"),
    # An address of RFC 5737's documentation range.
    ("ip", "address", "add", "192.0.2.1/24", "dev", "quiet0"),
    ("ip", "link", "set", "quiet0", "up"),
    ("ip", "route", "add", "default", "dev", "quiet0"),
)


class QuietNetwork:
    def __init__(self, forwarder: PortForwarder) -> None:
        self.forwarder = forwarder

    async def run(self, command: list[str]) -> int:
        """The command's exit code. A Ctrl-C is passed on to it once and waited for, so it can clean up."""
        for interface_command in INTERFACE_COMMANDS:
            process = await asyncio.create_subprocess_exec(*interface_command)
            if await process.wait() != 0:
                raise SystemExit(f"{' '.join(interface_command)} failed")
        async with asyncio.TaskGroup() as task_group:
            forwarding = task_group.create_task(self.forwarder.serve_namespace_side())
            process = await asyncio.create_subprocess_exec(*command)
            try:
                exit_code = await process.wait()
            except asyncio.CancelledError:
                process.send_signal(signal.SIGINT)
                # Its cleanup still talks to the stack: the ports stay open until it ends.
                await process.wait()
                raise
            forwarding.cancel()
        return exit_code


if __name__ == "__main__":
    socket_folder, port_list, *command = sys.argv[1:]
    port_forwarder = PortForwarder(Path(socket_folder), ports=[int(port) for port in port_list.split(",")])
    sys.exit(uvloop.run(QuietNetwork(port_forwarder).run(command)))
