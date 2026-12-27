from structlog.typing import EventDict, WrappedLogger


class LevelUppercaser:
    """Writes the level as ``INFO``, not structlog's ``info``."""

    def __call__(self, _: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        level = event_dict.get("level")
        if level:
            event_dict["level"] = level.upper()
        return event_dict
