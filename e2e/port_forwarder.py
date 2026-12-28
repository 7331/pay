"""Local TCP ports carried in and out of a network namespace over unix sockets, which namespaces do not separate."""

import asyncio
from pathlib import Path
import socket

CHUNK_BYTES = 65536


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
        async with asyncio.TaskGroup() as task_group:
            for port in self.ports:
                listener = socket.create_server(("127.0.0.1", port))
                task_group.create_task(
                    self.serve(listener, target_family=socket.AF_UNIX, target_address=self.build_socket_path(port))
                )

    def build_socket_path(self, port: int) -> str:
        return str(self.socket_folder / f"{port}.sock")

    async def serve(
        self, listener: socket.socket, *, target_family: socket.AddressFamily, target_address: str | tuple[str, int]
    ) -> None:
        listener.setblocking(False)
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
            near_socket.setblocking(False)
            far_socket.setblocking(False)
            try:
                await asyncio.get_running_loop().sock_connect(far_socket, target_address)
            except OSError:
                return
            async with asyncio.TaskGroup() as task_group:
                task_group.create_task(self.copy_bytes(near_socket, target=far_socket))
                task_group.create_task(self.copy_bytes(far_socket, target=near_socket))

    async def copy_bytes(self, source: socket.socket, *, target: socket.socket) -> None:
        """Until the source's end, which is passed on. When either side is gone, both are ended, so the copy the other
        way ends too."""
        event_loop = asyncio.get_running_loop()
        try:
            while chunk := await event_loop.sock_recv(source, CHUNK_BYTES):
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
