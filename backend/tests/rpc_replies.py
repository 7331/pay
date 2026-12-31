import httpx
from pydantic_core import from_json


def answer_chain_id(request: httpx.Request, *, chain_id: int) -> httpx.Response | None:
    """The node's answer to ``eth_chainId``; None for any other request."""
    payload = from_json(request.content)
    if "eth_chainId" not in str(payload):
        return None
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": hex(chain_id)})
