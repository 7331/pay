"""Apart from the endpoint, so the health check that runs every 30 seconds does not load the whole RPC client."""

import ipaddress

import httpx2


def find_rpc_provider(rpc_url: str) -> str:
    """Who runs the node, as far as its URL says: the last two labels of its host, or the whole of an IP address. Two
    companies under one public suffix (``co.uk``) count as one, which only asks for one more provider."""
    host = httpx2.URL(rpc_url).host
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return ".".join(host.lower().split(".")[-2:])
