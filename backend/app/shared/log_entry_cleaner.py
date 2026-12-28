import re

from asgi_correlation_id import correlation_id
from structlog.typing import EventDict, WrappedLogger

DATABASE_DETAIL = re.compile(r"^DETAIL: .*$", re.MULTILINE)
# A quoted literal anywhere on a line: an exception message quoting its input.
QUOTED_VALUE = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"")
# The traceback's own frame lines, whose quoted string is a source path, not a value.
FRAME_LINE = re.compile(r'^\s*File "')


class LogEntryCleaner:
    """The last step of every log line: adds the request's id and takes quoted values and Postgres DETAIL lines out of a
    traceback. The level is written ``INFO``, and uvicorn's ``color_message``, the message again, goes."""

    def __call__(self, _: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict["level"] = event_dict["level"].upper()
        event_dict["correlation_id"] = correlation_id.get() or "-"
        event_dict.pop("color_message", None)
        match event_dict.get("exception"):
            case str() as rendered:
                without_details = DATABASE_DETAIL.sub("DETAIL:  [redacted]", rendered)
                event_dict["exception"] = "\n".join(self.redact_line(line) for line in without_details.split("\n"))
        return event_dict

    def redact_line(self, line: str) -> str:
        """One traceback line with its quoted literals replaced; a frame line is left alone."""
        if FRAME_LINE.match(line):
            return line
        return QUOTED_VALUE.sub("'[redacted]'", line)
