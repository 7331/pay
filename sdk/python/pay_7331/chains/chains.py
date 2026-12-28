from pay_7331.models import ListedChain, Page
from pay_7331.transport.http_transport import HTTPTransport
from pay_7331.transport.models import APIRequest


class Chains:
    """``pay.chains``: the networks a new invoice can use, and their coins."""

    def __init__(self, transport: HTTPTransport) -> None:
        self.transport = transport

    def list(self) -> Page[ListedChain]:
        """Every network at once."""
        return self.transport.send(APIRequest(method="GET", path=("chains",)), response_model=Page[ListedChain])
