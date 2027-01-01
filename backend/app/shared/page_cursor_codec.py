"""The opaque (time, id) cursor of a list that reads newest first: an account's invoices, quantity links, schedules
and deposit addresses by when they were made, a schedule's invoices by the period they bill."""

import base64
from datetime import datetime
from http import HTTPStatus
import re

from fastapi import HTTPException

from app.shared.enums import RequestErrorCode


def encode_next_cursor(positions: list[tuple[datetime, str]], *, page_limit: int) -> str | None:
    """The cursor of the page's last row, from the (time, id) of every row read. One row is read past the page, so
    there is a cursor only when another page has rows and "Load older" never reads an empty one."""
    if len(positions) <= page_limit:
        return None
    moment, row_id = positions[page_limit - 1]
    return base64.urlsafe_b64encode(f"{moment.isoformat()}|{row_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        moment_text, row_id = decode_url_safe_base64_text(cursor).split("|", 1)
        return datetime.fromisoformat(moment_text), row_id
    except ValueError as error:
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CURSOR_INVALID) from error


def decode_url_safe_base64_text(
    text: str,
    *,
    # Only the base64url alphabet and its padding: Python 3.15 drops (with a FutureWarning, an untyped stderr line) the
    # characters ``urlsafe_b64decode`` used to reject, so anything else is rejected here first.
    url_safe_base64_text_pattern: re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]+=*"),
) -> str:
    """``ValueError`` (``binascii.Error`` is one) for anything ``encode_next_cursor`` did not write."""
    if url_safe_base64_text_pattern.fullmatch(text) is None:
        raise ValueError("not base64url")
    if "\x00" in (decoded_text := base64.urlsafe_b64decode(text.encode()).decode()):
        raise ValueError("a cursor holds no NUL character, which Postgres text cannot store")
    return decoded_text
