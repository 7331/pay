"""Where a webhook may be sent (SSRF guard, 2026-10-12).

The URL is the account's to choose, so the API must never be made to POST into its own networks. When saved, a URL
must be https with a host and no user info, and an IP literal must be global. At send time the host is resolved, every
address it resolves to must be global (``ipaddress``'s ``is_global``: allocated for public networks in IANA's special-
purpose registries, which rules out loopback, private, link-local, shared, documentation and reserved ranges;
https://docs.python.org/3/library/ipaddress.html#ipaddress.IPv4Address.is_global) and not multicast, and the request
then connects to the checked address itself, with the original ``Host`` and, for https, the hostname for SNI and
certificate verification (httpx's ``sni_hostname`` extension,
https://www.python-httpx.org/advanced/extensions/#sni_hostname). So a DNS answer that changes between check and
connect (rebinding) cannot reach an unchecked address. Standard Webhooks asks for exactly this filtering
(https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md, "SSRF").
``PAY_WEBHOOK_ALLOW_PRIVATE_HOSTS`` (the e2e stack only) lifts the address check and allows http.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import SplitResult, urlsplit

from app.payments.account_webhooks.enums import AccountWebhookFailureReason
from app.payments.account_webhooks.models import CheckedReceiverAddress
from app.payments.account_webhooks.tables import WEBHOOK_URL_MAXIMUM_LENGTH
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode

RESOLVE_TIMEOUT_SECONDS = 5.0
DEFAULT_PORTS = {"https": 443, "http": 80}


class ReceiverAddressResolver:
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

    def split_webhook_url(self, webhook_url: str, *, field_name: str = "url") -> SplitResult:
        """The URL's parts, or 400 naming the request's field and what is wrong with it."""
        allowed_schemes = {"https", "http"} if self.allow_private_hosts else {"https"}
        if len(webhook_url) > WEBHOOK_URL_MAXIMUM_LENGTH or any(
            character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in webhook_url
        ):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message=f"{field_name}: an https:// URL of at most 2048 characters, no spaces",
            )
        try:
            parts = urlsplit(webhook_url)
            hostname = parts.hostname
            _port = parts.port
        except ValueError as parse_error:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"{field_name}: not a URL"
            ) from parse_error
        if parts.scheme not in allowed_schemes or not hostname:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"{field_name}: an https:// URL with a host is required"
            )
        if parts.username is not None or parts.password is not None or parts.fragment:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"{field_name}: no user name, password or #fragment"
            )
        try:
            literal_address = ipaddress.ip_address(hostname)
        except ValueError:
            literal_address = None
        if literal_address is not None and not self.allow_private_hosts and not self.is_global_address(literal_address):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"{field_name}: that address is not on the public internet"
            )
        if not self.allow_private_hosts and (hostname == "localhost" or hostname.endswith(".localhost")):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message=f"{field_name}: that address is not on the public internet"
            )
        return parts

    async def resolve_receiver_address(self, webhook_url: str) -> CheckedReceiverAddress | AccountWebhookFailureReason:
        """Resolves the URL's host now and checks every address; when it may not be sent to, the reason a delivery
        records."""
        parts = self.split_webhook_url(webhook_url)
        try:
            # The ASCII (IDNA) form, which the resolver would make itself and the ``Host`` header needs.
            hostname = (parts.hostname or "").encode("idna").decode("ascii")
        except UnicodeError:  # an empty or over-long label: no such host can exist
            return AccountWebhookFailureReason.UNRESOLVABLE_HOST
        port = parts.port or DEFAULT_PORTS[parts.scheme]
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
            return AccountWebhookFailureReason.REFUSED_ADDRESS
        checked_address = addresses[0]
        address_text = f"[{checked_address}]" if checked_address.version == 6 else str(checked_address)
        path_and_query = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        host_text = f"[{hostname}]" if ":" in hostname else hostname
        return CheckedReceiverAddress(
            request_url=f"{parts.scheme}://{address_text}:{port}{path_and_query}",
            host_header=host_text if parts.port is None else f"{host_text}:{port}",
            hostname=hostname,
            scheme=parts.scheme,
        )
