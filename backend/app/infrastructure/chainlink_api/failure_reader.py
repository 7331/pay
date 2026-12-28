from app.infrastructure.chainlink_api.models import ChainlinkFailure


class ChainlinkFailureReader:
    """Says which Chainlink failure a caught error is; None for any other ``ConnectionError`` (a socket's, a database
    driver's, an EVM JSON-RPC failure), which the handler raises again."""

    def find_failure(self, error: BaseException) -> ChainlinkFailure | None:
        match error:
            case ConnectionError(args=(ChainlinkFailure() as failure,)):
                return failure
            case _:
                return None
