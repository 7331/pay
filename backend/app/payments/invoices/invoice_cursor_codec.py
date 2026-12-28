import base64
import binascii
from datetime import datetime

from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.cursors import UrlSafeBase64CursorDecoder
from app.shared.enums import ApiErrorCode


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
            moment_text, row_id = UrlSafeBase64CursorDecoder().decode_url_safe_base64_cursor(cursor).split("|", 1)
            return datetime.fromisoformat(moment_text), row_id
        except (ValueError, binascii.Error) as error:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="cursor: not a cursor this API returned"
            ) from error
