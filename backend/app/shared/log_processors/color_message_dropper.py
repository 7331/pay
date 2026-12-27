from structlog.typing import EventDict, WrappedLogger


class ColorMessageDropper:
    """Drops uvicorn's ``color_message`` extra: the same text as the message, with terminal escapes."""

    def __call__(self, _: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict.pop("color_message", None)
        return event_dict
