from asgi_correlation_id import correlation_id
from structlog.typing import EventDict, WrappedLogger


class CorrelationIdAdder:
    """Attaches the request's correlation id; ``-`` outside a request (the watcher loops). It is read from
    asgi-correlation-id's contextvar, which ``ServerMintedCorrelationIdMiddleware`` sets per request."""

    def __call__(self, _: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict["correlation_id"] = correlation_id.get() or "-"
        return event_dict
