import logging
import re
import sys

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger


def build_shared_processors() -> list[Processor]:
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
    _: WrappedLogger,
    __: str,
    event_dict: EventDict,
    *,
    database_detail: re.Pattern[str] = re.compile(r"^DETAIL: .*$", re.MULTILINE),
    # A quoted literal anywhere on a line: an exception message quoting its input.
    quoted_value: re.Pattern[str] = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\""),
    # The traceback's own frame lines, whose quoted string is a source path, not a value.
    frame_line: re.Pattern[str] = re.compile(r'^\s*File "'),
) -> EventDict:
    """The structlog processor every line ends with: ``-`` for the id of a line outside any request
    (``app.request_middleware`` binds a request's own), and no quoted values or Postgres DETAIL lines in a traceback. The
    level is written ``INFO``, and uvicorn's ``color_message``, the message again, goes."""
    event_dict["level"] = event_dict["level"].upper()
    event_dict.setdefault("correlation_id", "-")
    event_dict.pop("color_message", None)
    match event_dict.get("exception"):
        case str() as traceback_text:
            event_dict["exception"] = "\n".join(
                line if frame_line.match(line) else quoted_value.sub("'[redacted]'", line)
                for line in database_detail.sub("DETAIL:  [redacted]", traceback_text).split("\n")
            )
    return event_dict


def configure_logging(log_level: str) -> None:
    """JSON on stderr, or a readable console renderer when stderr is a terminal, for our lines and the libraries'."""
    processors = build_shared_processors()
    if not (interactive := sys.stderr.isatty()):
        processors.append(structlog.processors.format_exc_info)
    renderer = (
        structlog.dev.ConsoleRenderer(event_key="message") if interactive else structlog.processors.JSONRenderer()
    )
    # Refill the configured list in place: a logger cached on first use keeps a reference to it.
    configured = structlog.get_config()["processors"]
    configured[:] = [*processors, clean_log_entry, structlog.stdlib.ProcessorFormatter.wrap_for_formatter]
    structlog.configure(
        processors=configured,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        # Foreign records run the shared chain plus ExtraAdder, so a library's ``extra={...}`` fields survive.
        foreign_pre_chain=[*processors, structlog.stdlib.ExtraAdder(), clean_log_entry],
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
    # Loggers uvicorn's own dictConfig gives a plain-text handler and ``propagate: False``; their records go to the
    # root handler instead.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    # Library loggers pinned to WARNING. ``uvicorn.access`` logs the request target verbatim;
    # ``app.request_middleware`` writes the one line per request instead.
    for name in (
        "sqlalchemy.engine",
        "watchfiles",
        "httpx",
        "httpcore",
        "httpx2",
        "httpcore2",
        "asyncio",
        "uvicorn.access",
    ):
        logging.getLogger(name).setLevel(logging.WARNING)
