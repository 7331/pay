"""Known-bad logging, scanned explicitly by CI's self-test though it lives outside app/."""

import hmac
import logging

from PIL import Image
import structlog
from structlog.contextvars import bind_contextvars

from app.shared.logging import EventLogger

logger = structlog.get_logger(__name__)
standard_logger = logging.getLogger(__name__)
logger.info("Untyped fields", untyped_field="value")
bind_contextvars(invoice_id="inv_x")
logger.new(untyped_field="value")

# Native constructors must not be mistaken for logger context.
Image.new("RGB", (1, 1))
hmac.new(b"synthetic-key", b"synthetic-message", "sha256")

# The typed logger's own methods must not be mistaken for untyped emission, any other spelling on it must.
event_logger = EventLogger(__name__)


def log_through_the_typed_logger(event, failure) -> None:
    event_logger.emit(event, exception=failure)
    event_logger.exception(event)


def log_past_the_typed_logger(failure) -> None:
    event_logger.info("Untyped message")
    standard_logger.exception("Untyped message", exc_info=failure)
