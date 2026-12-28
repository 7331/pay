import logging
import re
import sys

from asgi_correlation_id import correlation_id
import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

# Loggers uvicorn's own dictConfig gives a plain-text handler and ``propagate: False``; their records go to the
# root handler instead.
UVICORN_LOGGERS: tuple[str, ...] = ("uvicorn", "uvicorn.error", "uvicorn.access")

# Library loggers pinned to WARNING. ``uvicorn.access`` logs the request target verbatim;
# ``app.request_middleware`` writes the one line per request instead.
NOISY_LOGGERS: tuple[str, ...] = ("sqlalchemy.engine", "watchfiles", "httpx", "httpcore", "asyncio", "uvicorn.access")

DATABASE_DETAIL = re.compile(r"^DETAIL: .*$", re.MULTILINE)
# A quoted literal anywhere on a line: an exception message quoting its input.
QUOTED_VALUE = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"")
# The traceback's own frame lines, whose quoted string is a source path, not a value.
FRAME_LINE = re.compile(r'^\s*File "')


class LoggingConfigurator:
    """Sets up JSON logs on stderr, the same for our lines and the libraries' (uvicorn, SQLAlchemy, httpx). A line never
    holds a key, a token, a client IP, a username, a note, a request body or a URL that may carry a key."""

    def build_shared_processors(self) -> list[Processor]:
        """Processors shared by native structlog events and foreign (stdlib) records."""
        return [
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
            structlog.processors.StackInfoRenderer(),
        ]

    def clean_log_entry(
        self, _: WrappedLogger, __: str, event_dict: EventDict
    ) -> EventDict:  # structlog's processor call
        """The last step of every log line: adds the request's id and takes quoted values and Postgres DETAIL lines out
        of a traceback. The level is written ``INFO``, and uvicorn's ``color_message``, the message again, goes."""
        event_dict["level"] = event_dict["level"].upper()
        event_dict["correlation_id"] = correlation_id.get() or "-"
        event_dict.pop("color_message", None)
        match event_dict.get("exception"):
            case str() as traceback_text:
                event_dict["exception"] = "\n".join(
                    line if FRAME_LINE.match(line) else QUOTED_VALUE.sub("'[redacted]'", line)
                    for line in DATABASE_DETAIL.sub("DETAIL:  [redacted]", traceback_text).split("\n")
                )
        return event_dict

    def configure_logging(self, log_level: str) -> None:
        """JSON on stderr, or a readable console renderer when stderr is a terminal."""
        interactive = sys.stderr.isatty()
        processors = self.build_shared_processors()
        if not interactive:
            processors.append(structlog.processors.format_exc_info)
        renderer = (
            structlog.dev.ConsoleRenderer(event_key="message") if interactive else structlog.processors.JSONRenderer()
        )
        # Refill the configured list in place: a logger cached on first use keeps a reference to it.
        configured = structlog.get_config()["processors"]
        configured[:] = [*processors, self.clean_log_entry, structlog.stdlib.ProcessorFormatter.wrap_for_formatter]
        structlog.configure(
            processors=configured,
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
            cache_logger_on_first_use=True,
        )
        formatter = structlog.stdlib.ProcessorFormatter(
            # Foreign records run the shared chain plus ExtraAdder, so a library's ``extra={...}`` fields survive.
            foreign_pre_chain=[*processors, structlog.stdlib.ExtraAdder(), self.clean_log_entry],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.EventRenamer("message"),
                renderer,
            ],
        )
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root = logging.getLogger()
        root.setLevel(logging.getLevelNamesMapping()[log_level])
        root.handlers = [stream_handler]
        for name in UVICORN_LOGGERS:
            uvicorn_logger = logging.getLogger(name)
            uvicorn_logger.handlers = []
            uvicorn_logger.propagate = True
        for name in NOISY_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)
