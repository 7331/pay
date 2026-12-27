import logging
import sys

import structlog
from structlog.typing import Processor

from app.shared.log_processors.color_message_dropper import ColorMessageDropper
from app.shared.log_processors.correlation_id_adder import CorrelationIdAdder
from app.shared.log_processors.level_uppercaser import LevelUppercaser
from app.shared.log_processors.traceback_redactor import TracebackRedactor

# Loggers uvicorn's own dictConfig gives a plain-text handler and ``propagate: False``; their records go to the
# root handler instead.
UVICORN_LOGGERS: tuple[str, ...] = ("uvicorn", "uvicorn.error", "uvicorn.access")

# Library loggers pinned to WARNING. ``uvicorn.access`` logs the request target verbatim;
# ``app.request_log_middleware`` writes the one line per request instead.
NOISY_LOGGERS: tuple[str, ...] = ("sqlalchemy.engine", "watchfiles", "httpx", "httpcore", "asyncio", "uvicorn.access")


class LoggingConfigurator:
    """Structured JSON logging via structlog, one configured root.

    Rendering happens in a structlog ``ProcessorFormatter`` on the stdlib stream handler, so app records and foreign
    records (uvicorn, SQLAlchemy, httpx) render through the same pipeline. stderr is the only sink: Docker collects
    it. The schema is ``level`` / ``logger`` / ``timestamp`` / ``message`` / ``operation`` plus the event's fields,
    the bound context and ``correlation_id``.
    """

    def build_shared_processors(self) -> list[Processor]:
        """Processors shared by native structlog events and foreign (stdlib) records."""
        return [
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            LevelUppercaser(),
            CorrelationIdAdder(),
            structlog.stdlib.add_logger_name,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
            structlog.processors.StackInfoRenderer(),
        ]

    def configure_logging(self, log_level: str) -> None:
        """JSON on stderr, or a readable console renderer when stderr is a terminal."""
        interactive = sys.stderr.isatty()
        processors = self.build_shared_processors()
        if not interactive:
            processors.extend([structlog.processors.format_exc_info, TracebackRedactor()])
        renderer = (
            structlog.dev.ConsoleRenderer(event_key="message") if interactive else structlog.processors.JSONRenderer()
        )
        # Refill the configured list in place: a logger cached on first use keeps a reference to it.
        configured = structlog.get_config()["processors"]
        configured[:] = [*processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter]
        structlog.configure(
            processors=configured,
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
            cache_logger_on_first_use=True,
        )
        formatter = structlog.stdlib.ProcessorFormatter(
            # Foreign records run the shared chain plus ExtraAdder, so a library's ``extra={...}`` fields survive.
            foreign_pre_chain=[*processors, structlog.stdlib.ExtraAdder(), ColorMessageDropper()],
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
