from pay_7331.models import Page, Rate
from pay_7331.transport.http_transport import HTTPTransport
from pay_7331.transport.models import APIRequest


class Rates:
    """``pay.rates``: what each coin is worth in USD and EUR now."""

    def __init__(self, transport: HTTPTransport) -> None:
        self.transport = transport

    def list(self) -> Page[Rate]:
        """Every coin on every network at once."""
        return self.transport.send(APIRequest(method="GET", path=("rates",)), response_model=Page[Rate])
