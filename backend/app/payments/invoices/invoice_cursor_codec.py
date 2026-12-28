import base64
import binascii
from datetime import datetime
from http import HTTPStatus
import re

from fastapi import HTTPException

from app.shared.enums import RequestErrorCode

# Only the base64url alphabet and its padding: Python 3.15 drops (with a FutureWarning, an untyped stderr line) the
# characters ``urlsafe_b64decode`` used to refuse, so anything else is refused here first.
URL_SAFE_BASE64_TEXT_PATTERN = re.compile(r"[A-Za-z0-9_-]+=*")


class InvoiceCursorCodec:
    """The opaque (time, id) cursor of a list that reads newest first: an account's invoices, quantity links, schedules
    and deposit addresses by when they were made, a schedule's invoices by the period they bill."""

    def encode_next_cursor(self, positions: list[tuple[datetime, str]], *, page_limit: int) -> str | None:
        """The cursor of the page's last row, from the (time, id) of every row read. One row is read past the page, so
        there is a cursor only when another page has rows and "Load older" never reads an empty one."""
        if len(positions) <= page_limit:
            return None
        moment, row_id = positions[page_limit - 1]
        return base64.urlsafe_b64encode(f"{moment.isoformat()}|{row_id}".encode()).decode()

    def decode_cursor(self, cursor: str) -> tuple[datetime, str]:
        try:
            moment_text, row_id = self.decode_url_safe_base64_text(cursor).split("|", 1)
            return datetime.fromisoformat(moment_text), row_id
        except (ValueError, binascii.Error) as error:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CURSOR_INVALID) from error

    def decode_url_safe_base64_text(self, text: str) -> str:
        """``ValueError`` (``binascii.Error`` is one) for anything ``encode_next_cursor`` did not write."""
        if URL_SAFE_BASE64_TEXT_PATTERN.fullmatch(text) is None:
            raise ValueError("not base64url")
        decoded_text = base64.urlsafe_b64decode(text.encode()).decode()
        if "\x00" in decoded_text:
            raise ValueError("a cursor holds no NUL character, which Postgres text cannot store")
        return decoded_text
