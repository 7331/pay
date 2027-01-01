"""Runs a command in this process's own network namespace, where nothing changes while it runs:

    unshare [--map-root-user] --net python e2e/stack/quiet_network.py SOCKET_FOLDER PORT[,PORT...] COMMAND [ARGUMENT...]

Chromium drops every request under way when a network interface of the machine comes or goes (ERR_NETWORK_CHANGED), and
each container another e2e stack starts or stops is one. Here it sees a loopback and one idle interface (without a second
one ``navigator.onLine`` is false). The named ports of 127.0.0.1 lead to the host's (``PortForwarder``); nothing else is
reachable, but Docker still is, over its unix socket.
"""

import asyncio
from contextlib import ExitStack
from pathlib import Path
import signal
import socket
import sys

import uvloop


class PortForwarder:
    """A port's socket is ``<port>.sock`` in ``socket_folder``. Both ends serve until they are cancelled."""

    def __init__(self, socket_folder: Path, *, ports: list[int]) -> None:
        self.socket_folder = socket_folder
        self.ports = ports

    def listen_on_sockets(self) -> dict[int, socket.socket]:
        """On the host: a listener per port, on its socket; ``serve_host_side`` answers it."""
        listeners = {}
        for port in self.ports:
            listeners[port] = socket.socket(socket.AF_UNIX)
            listeners[port].bind(self.build_socket_path(port))
            listeners[port].listen()
        return listeners

    async def serve_host_side(self, listeners: dict[int, socket.socket]) -> None:
        """Whoever connects to a port's socket talks to that port."""
        async with asyncio.TaskGroup() as task_group:
            for port, listener in listeners.items():
                task_group.create_task(
                    self.serve(listener, target_family=socket.AF_INET, target_address=("127.0.0.1", port))
                )

    async def serve_namespace_side(self) -> None:
        """In the namespace: whoever connects to a port talks to its socket."""
        with ExitStack() as exit_stack:
            listeners = [
                (port, exit_stack.enter_context(socket.create_server(("127.0.0.1", port)))) for port in self.ports
            ]
            async with asyncio.TaskGroup() as task_group:
                for port, listener in listeners:
                    task_group.create_task(
                        self.serve(listener, target_family=socket.AF_UNIX, target_address=self.build_socket_path(port))
                    )

    def build_socket_path(self, port: int) -> str:
        return str(self.socket_folder / f"{port}.sock")

    async def serve(
        self, listener: socket.socket, *, target_family: socket.AddressFamily, target_address: str | tuple[str, int]
    ) -> None:
        listener.setblocking(False)  # noqa: FBT003 (the standard library takes it by position only)
        with listener:
            async with asyncio.TaskGroup() as task_group:
                while True:
                    near_socket, _ = await asyncio.get_running_loop().sock_accept(listener)
                    far_socket = socket.socket(target_family)
                    task_group.create_task(
                        self.carry_connection(near_socket, far_socket=far_socket, target_address=target_address)
                    )

    async def carry_connection(
        self, near_socket: socket.socket, *, far_socket: socket.socket, target_address: str | tuple[str, int]
    ) -> None:
        """Both ways until both ends are done. Nobody listening yet (a stack still starting) closes the connection."""
        with near_socket, far_socket:
            near_socket.setblocking(False)  # noqa: FBT003 (the standard library takes it by position only)
            far_socket.setblocking(False)  # noqa: FBT003 (the standard library takes it by position only)
            try:
                await asyncio.get_running_loop().sock_connect(far_socket, target_address)
            except OSError:
                return
            async with asyncio.TaskGroup() as task_group:
                task_group.create_task(self.copy_bytes(near_socket, target=far_socket))
                task_group.create_task(self.copy_bytes(far_socket, target=near_socket))

    async def copy_bytes(self, source: socket.socket, *, target: socket.socket, chunk_bytes: int = 65536) -> None:
        """Until the source's end, which is passed on. When either side is gone, both are ended, so the copy the other
        way ends too."""
        event_loop = asyncio.get_running_loop()
        try:
            while chunk := await event_loop.sock_recv(source, chunk_bytes):
                await event_loop.sock_sendall(target, chunk)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            for ended_socket in (source, target):
                self.end_connection(ended_socket)

    def end_connection(self, ended_socket: socket.socket) -> None:
        try:
            ended_socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            # Its other side ended it already.
            return

    async def run_command(self, command: list[str]) -> int:
        """The command's exit code. A Ctrl-C is passed on to it once and waited for, so it can clean up."""
        for interface_command in (
            ("ip", "link", "set", "lo", "up"),
            ("ip", "link", "add", "quiet0", "type", "dummy"),
            # An address of RFC 5737's documentation range.
            ("ip", "address", "add", "192.0.2.1/24", "dev", "quiet0"),
            ("ip", "link", "set", "quiet0", "up"),
            ("ip", "route", "add", "default", "dev", "quiet0"),
        ):
            if await (process := await asyncio.create_subprocess_exec(*interface_command)).wait() != 0:
                raise SystemExit(f"{' '.join(interface_command)} failed")
        async with asyncio.TaskGroup() as task_group:
            forwarding = task_group.create_task(self.serve_namespace_side())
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
    sys.exit(uvloop.run(port_forwarder.run_command(command)))
