from collections.abc import Generator
from contextlib import contextmanager
import logging
from typing import ClassVar

from pydantic import BaseModel, ConfigDict
import structlog


class LogEvent(BaseModel):
    """A validated application record; subclasses fix its message and operation. A field's name on the wire is its
    serialization alias when it has one."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, serialize_by_alias=True)

    level: ClassVar[int] = logging.INFO
    message: ClassVar[str]
    operation: ClassVar[str]


class LogContext(BaseModel):
    """Identifiers admitted to a scope's log context; never submitted payloads or secrets."""

    model_config = ConfigDict(frozen=True)

    chain_key: str | None = None
    invoice_id: str | None = None
    operation_id: int | None = None


class EventLogger:
    """A module's logger: ``logger = EventLogger(__name__)``, lazy on the process's structlog configuration
    (``app.shared.logging_configurator``).

    Every record is a typed ``LogEvent`` from the owning package's ``models.py``: a fixed message and operation,
    values in fields. Per-scope context (a chain, an invoice id, an operation id) is bound once with
    ``bound_log_context`` and merged into every line in that scope.
    """

    def __init__(self, name: str) -> None:
        self.bound_logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)

    def emit(self, event: LogEvent, *, exception: bool | BaseException = False) -> None:
        """Write one typed record, with an exception's traceback when given (also outside its except block)."""
        self.bound_logger.log(
            event.level, event.message, operation=event.operation, **event.model_dump(), exc_info=exception
        )

    def exception(self, event: LogEvent) -> None:
        """Write one typed record with the traceback of the exception being handled. The name ``exception`` is the
        one ruff's BLE001 recognises as logging a broad catch."""
        self.emit(event, exception=True)

    @contextmanager
    def bound_log_context(self, context: LogContext) -> Generator[None]:
        """Bind the supplied fields for the ``with`` block; every line written inside it carries them."""
        with structlog.contextvars.bound_contextvars(**context.model_dump(exclude_unset=True)):
            yield
