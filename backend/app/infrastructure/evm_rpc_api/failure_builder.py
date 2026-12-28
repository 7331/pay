from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.models import EvmRpcFailure


class EvmRpcFailureBuilder:
    """Builds the ``ConnectionError`` to raise for a failed EVM JSON-RPC call: it holds one ``EvmRpcFailure``, which
    ``EvmRpcFailureReader`` takes back out. Nothing else constructs one."""

    def build(self, kind: EvmRpcFailureKind, *, message: str, pause_seconds: int | None = None) -> ConnectionError:
        return ConnectionError(EvmRpcFailure(kind=kind, message=message, pause_seconds=pause_seconds))
