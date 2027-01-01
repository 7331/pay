"""A webhook receiver, and a stand-in for Discord's Execute Webhook, run in a container on the e2e stack's network (the
host firewall drops container traffic to host ports). Every POST is appended to ``webhook_receiver_file`` as one JSON
line. One file on purpose, and only packages the backend image has: fork_stack.py passes its text to ``python -c``.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import threading
from typing import ClassVar

from pydantic_core import from_json, to_json
from pydantic_settings import BaseSettings


class WebhookReceiverSettings(BaseSettings):
    # A throwaway container's own /tmp; fork_stack.py reads it there.
    webhook_receiver_file: Path = Path("/tmp/webhook_received.jsonl")  # noqa: S108
    # Comma-separated event types: the first request of each webhook-id is answered 500, so the sender's retry shows.
    webhook_receiver_fail_once_types: str = ""
    # Comma-separated, answered a bare 404 (code 0): the API must stop on any 404, not only on ``Unknown Webhook``.
    discord_receiver_deleted_webhook_ids: str = ""
    # The first message containing it is answered 429 with ``retry_after``, as Discord does.
    discord_receiver_rate_limit_once_text: str = ""
    discord_receiver_retry_after_seconds: float = 1.5


class WebhookReceiverHandler(BaseHTTPRequestHandler):
    """Records and answers one POST of the gateway's, whose body is always a JSON object. The server makes a handler per
    connection, so what one request must know of the others is kept on the class, under its lock."""

    settings: ClassVar[WebhookReceiverSettings] = WebhookReceiverSettings()
    failed_webhook_ids: ClassVar[set[str]] = set()
    rate_limited_discord_contents: ClassVar[set[str]] = set()
    received_file_lock: ClassVar[threading.Lock] = threading.Lock()

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if (discord_path := re.match(r"/api/v10/webhooks/([^/?]*)", self.path)) is not None:
            self.answer_discord(body, discord_webhook_id=discord_path.group(1))
            return
        webhook_id = self.headers["webhook-id"]
        fail_once_types = self.settings.webhook_receiver_fail_once_types.split(",")
        with self.received_file_lock:
            if fail_this_time := (
                from_json(body).get("type") in fail_once_types and webhook_id not in self.failed_webhook_ids
            ):
                self.failed_webhook_ids.add(webhook_id)
            answered_status = 500 if fail_this_time else 204
            self.record({
                "path": self.path,
                "headers": {
                    name: self.headers[name] for name in ("webhook-id", "webhook-timestamp", "webhook-signature")
                },
                "body": body,
                "answered_status": answered_status,
            })  # fmt: skip
        self.send_response(answered_status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def answer_discord(self, body: str, *, discord_webhook_id: str) -> None:
        with self.received_file_lock:
            answered_status, answer_body = self.choose_discord_answer(discord_webhook_id, body=body)
            self.record({
                "discord": True, "path": self.path, "user_agent": self.headers["User-Agent"], "body": body,
                "answered_status": answered_status,
            })  # fmt: skip
        self.send_response(answered_status)
        if answered_status == 429:
            self.send_header("Retry-After", "2")
            self.send_header("X-RateLimit-Remaining", "0")
            self.send_header("X-RateLimit-Reset-After", str(self.settings.discord_receiver_retry_after_seconds))
        if answer_body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer_body)))
        self.end_headers()
        self.wfile.write(answer_body)

    def choose_discord_answer(self, discord_webhook_id: str, *, body: str) -> tuple[int, bytes]:
        """Discord's answer to Execute Webhook: (status, JSON body or nothing)."""
        deleted_webhook_ids = self.settings.discord_receiver_deleted_webhook_ids.split(",")
        if discord_webhook_id and discord_webhook_id in deleted_webhook_ids:
            return 404, to_json({"message": "404: Not Found", "code": 0})
        content = str(from_json(body)["content"])
        rate_limited_text = self.settings.discord_receiver_rate_limit_once_text
        if rate_limited_text and rate_limited_text in content and not self.rate_limited_discord_contents:
            self.rate_limited_discord_contents.add(content)
            return 429, to_json({
                "message": "You are being rate limited.",
                "retry_after": self.settings.discord_receiver_retry_after_seconds,
                "global": False,
            })  # fmt: skip
        return 204, b""

    def record(self, record: dict[str, object]) -> None:
        with self.settings.webhook_receiver_file.open("a") as received_file:
            received_file.write(to_json(record, ensure_ascii=True).decode() + "\n")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002  # http.server's signature
        return


if __name__ == "__main__":
    WebhookReceiverHandler.settings.webhook_receiver_file.touch()
    # The container's own interface on the stack's network.
    ThreadingHTTPServer(("0.0.0.0", 8080), WebhookReceiverHandler).serve_forever()  # noqa: S104
