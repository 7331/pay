from collections.abc import Callable
import ipaddress

from fastapi import Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import SecretStr
from starlette.requests import HTTPConnection
from starlette.routing import Match

UNKNOWN_CLIENT_IP_ADDRESS = "unknown"


class RequestReader:
    """Reads the client's real IP address, the bearer token and the route's template from a request. ``X-Real-IP`` counts only from an
    address in ``PAY_TRUSTED_PROXY_ADDRESSES``, since other containers share the proxy's network and could send it too.
    Behind Cloudflare the proxy works out the address, and we never read ``CF-Connecting-IP`` ourselves."""

    def read_client_ip_address(self, connection: HTTPConnection, *, trusted_proxy_addresses: frozenset[str]) -> str:
        peer_host = connection.client.host if connection.client is not None else ""
        try:
            peer_address = ipaddress.ip_address(peer_host)
        except ValueError:
            return UNKNOWN_CLIENT_IP_ADDRESS
        if str(peer_address) not in trusted_proxy_addresses:
            return str(peer_address)
        if (forwarded := connection.headers.get("x-real-ip")) is None:
            return str(peer_address)
        try:
            return str(ipaddress.ip_address(forwarded.strip()))
        except ValueError:
            return str(peer_address)

    def read_bearer_api_token(self, request: Request) -> SecretStr | None:
        """The token of an ``Authorization: Bearer ...`` header, not checked yet (the scheme matches case-insensitively,
        RFC 6750 section 2.1 and RFC 9110 section 11.1); None for no header or another scheme."""
        if (authorization := request.headers.get("authorization")) is None:
            return None
        scheme, _, credentials = authorization.strip().partition(" ")
        return SecretStr(credentials.strip()) if scheme.lower() == "bearer" else None

    def route_template(self, request: Request) -> str:
        """The matched route's full path template (``/api/v1/invoices/{invoice_id}``), never the path the caller sent.

        A request answered before routing (the rate limiter's 429) has no route in its scope; it is matched here the way
        the router would have, for the log line only.
        """
        if (route := request.scope.get("route")) is not None:
            return route.path
        for context in iter_route_contexts(request.app.router.routes) if "app" in request.scope else ():
            if context.path is not None and context.matches(request.scope)[0] == Match.FULL:
                return context.path
        return f"{request.method} (unrouted)"

    def route_depends_on(self, request: Request, *, dependency_call: Callable[..., object]) -> bool:
        """Whether the route the router will pick for this request, before it did, runs ``dependency_call``."""
        for context in iter_route_contexts(request.app.router.routes):
            if context.path is not None and context.matches(request.scope)[0] == Match.FULL:
                match context.original_route:
                    case APIRoute() as route:
                        return self.dependant_calls(route.dependant, dependency_call=dependency_call)
                    case _:
                        return False
        return False

    def dependant_calls(self, dependant: Dependant, *, dependency_call: Callable[..., object]) -> bool:
        """Whether ``dependency_call`` is anywhere in the dependency tree below ``dependant``."""
        return any(
            sub_dependant.call is dependency_call
            or self.dependant_calls(sub_dependant, dependency_call=dependency_call)
            for sub_dependant in dependant.dependencies
        )
