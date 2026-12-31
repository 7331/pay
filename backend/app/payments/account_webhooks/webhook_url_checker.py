"""Keeps webhooks from reaching our own networks (SSRF). The host is resolved at every send, every address it has must
be public, and the request goes to that checked address, so a DNS answer that changes in between cannot slip past
(https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md).
``PAY_WEBHOOK_ALLOW_PRIVATE_HOSTS`` turns this off, for the e2e stack only."""

import asyncio
from http import HTTPStatus
import ipaddress
import socket
from urllib.parse import SplitResult, urlsplit

from fastapi import HTTPException

from app.payments.account_webhooks.enums import AccountWebhookFailureReason
from app.payments.account_webhooks.models import CheckedReceiverAddress
from app.payments.account_webhooks.tables import WEBHOOK_URL_MAXIMUM_LENGTH
from app.shared.enums import RequestErrorCode

RESOLVE_TIMEOUT_SECONDS = 5.0
DEFAULT_PORTS = {"https": 443, "http": 80}


class WebhookURLChecker:
    """Checks a webhook URL when it is saved and the addresses its host resolves to before every send."""

    def __init__(self, *, allow_private_hosts: bool) -> None:
        self.allow_private_hosts = allow_private_hosts

    def is_global_address(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        match address:
            case ipaddress.IPv6Address(ipv4_mapped=ipaddress.IPv4Address() as mapped_address):
                checked_address = mapped_address
            case _:
                checked_address = address
        return checked_address.is_global and not checked_address.is_multicast

    def split_webhook_url(self, webhook_url: str) -> tuple[SplitResult, str]:
        """The URL's parts and its host, or 400 when events cannot be sent to it."""
        allowed_schemes = {"https", "http"} if self.allow_private_hosts else {"https"}
        if len(webhook_url) > WEBHOOK_URL_MAXIMUM_LENGTH or any(
            character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in webhook_url
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_INVALID)
        try:
            parts = urlsplit(webhook_url)
            hostname = parts.hostname
            port = parts.port
        except ValueError as parse_error:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_INVALID
            ) from parse_error
        if parts.scheme not in allowed_schemes or not hostname or port == 0:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_INVALID)
        if parts.username is not None or parts.password is not None or parts.fragment:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_INVALID)
        if not self.allow_private_hosts:
            self.check_public_hostname(hostname)
        return parts, hostname

    def check_public_hostname(self, hostname: str) -> None:
        if hostname == "localhost" or hostname.endswith(".localhost"):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_NOT_PUBLIC)
        try:
            literal_address = ipaddress.ip_address(hostname)
        except ValueError:
            literal_address = None
        if literal_address is not None and not self.is_global_address(literal_address):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.WEBHOOK_URL_NOT_PUBLIC)

    async def resolve_receiver_address(self, webhook_url: str) -> CheckedReceiverAddress | AccountWebhookFailureReason:
        """Resolves the URL's host now and checks every address; when it may not be sent to, the reason a delivery
        records."""
        parts, hostname = self.split_webhook_url(webhook_url)
        try:
            # The ASCII (IDNA) form, which the resolver would make itself and the ``Host`` header needs.
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError:  # an empty or over-long label: no such host can exist
            return AccountWebhookFailureReason.UNRESOLVABLE_HOST
        port = parts.port if parts.port is not None else DEFAULT_PORTS[parts.scheme]
        try:
            async with asyncio.timeout(RESOLVE_TIMEOUT_SECONDS):
                address_infos = await asyncio.get_running_loop().getaddrinfo(
                    hostname, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
                )
        except (OSError, TimeoutError):
            return AccountWebhookFailureReason.UNRESOLVABLE_HOST
        addresses = list(
            dict.fromkeys(
                ipaddress.ip_address(str(address_info[4][0]).split("%", 1)[0]) for address_info in address_infos
            )
        )
        if not addresses:
            return AccountWebhookFailureReason.UNRESOLVABLE_HOST
        if not self.allow_private_hosts and not all(self.is_global_address(address) for address in addresses):
            return AccountWebhookFailureReason.ADDRESS_NOT_PUBLIC
        checked_address = addresses[0]
        address_text = f"[{checked_address}]" if checked_address.version == 6 else str(checked_address)
        path_and_query = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        host_text = f"[{hostname}]" if ":" in hostname else hostname
        return CheckedReceiverAddress(
            request_url=f"{parts.scheme}://{address_text}:{port}{path_and_query}",
            host_header=host_text if parts.port is None else f"{host_text}:{port}",
            hostname=hostname,
        )
