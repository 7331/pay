from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.models import EvmRpcFailure

# A reverted call and an endpoint of another chain are answers, not an unavailable endpoint: failing over would only
# ask again.
UNAVAILABLE_KINDS = frozenset(
    {
        EvmRpcFailureKind.UNAVAILABLE,
        EvmRpcFailureKind.INSUFFICIENT_FUNDS,
        EvmRpcFailureKind.LOG_RANGE_REFUSED,
        EvmRpcFailureKind.LOG_HISTORY_REFUSED,
        EvmRpcFailureKind.LOG_BEYOND_HEAD_REFUSED,
        EvmRpcFailureKind.RATE_LIMITED,
    }
)


class EvmRpcFailureReader:
    """Says which EVM JSON-RPC failure a caught error is. Sockets and database drivers raise ``ConnectionError`` too
    (``ConnectionRefusedError``, ``ConnectionResetError``): those hold no ``EvmRpcFailure``, so every question here
    answers None or False for them and the handler raises them again."""

    def find_failure(self, error: BaseException) -> EvmRpcFailure | None:
        match error:
            case ConnectionError(args=(EvmRpcFailure() as failure,)):
                return failure
            case _:
                return None

    def find_kind(self, error: BaseException) -> EvmRpcFailureKind | None:
        failure = self.find_failure(error)
        return failure.kind if failure is not None else None

    def find_unavailable_failure(self, error: BaseException) -> EvmRpcFailure | None:
        """The failure when it is any kind of unavailable endpoint (``UNAVAILABLE_KINDS``)."""
        failure = self.find_failure(error)
        return failure if failure is not None and failure.kind in UNAVAILABLE_KINDS else None

    def is_unavailable(self, error: BaseException) -> bool:
        return self.find_unavailable_failure(error) is not None

    def is_unavailable_or_reverted(self, error: BaseException) -> bool:
        return self.is_unavailable(error) or self.find_kind(error) is EvmRpcFailureKind.EXECUTION_REVERTED
