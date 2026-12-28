from app.infrastructure.chainlink_api.enums import ChainlinkFailureKind
from app.infrastructure.chainlink_api.models import ChainlinkFailure


class ChainlinkFailureBuilder:
    """Builds the ``ConnectionError`` to raise for a failed Chainlink read: it holds one ``ChainlinkFailure``, which
    ``ChainlinkFailureReader`` takes back out. Nothing else constructs one."""

    def build(self, kind: ChainlinkFailureKind, *, message: str) -> ConnectionError:
        return ConnectionError(ChainlinkFailure(kind=kind, message=message))
