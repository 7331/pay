import base64
import binascii
from datetime import datetime

from app.payments.invoices.tables import Invoice
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.cursors import UrlSafeBase64CursorDecoder
from app.shared.enums import ApiErrorCode


class InvoiceCursorCodec:
    """The opaque (created_at, id) cursor of the account's invoice list; the static deposit address list's reads back the
    same way."""

    def encode_cursor(self, invoice: Invoice) -> str:
        return base64.urlsafe_b64encode(f"{invoice.created_at.isoformat()}|{invoice.id}".encode()).decode()

    def decode_cursor(self, cursor: str) -> tuple[datetime, str]:
        try:
            created_at_text, invoice_id = (
                UrlSafeBase64CursorDecoder().decode_url_safe_base64_cursor(cursor).split("|", 1)
            )
            return datetime.fromisoformat(created_at_text), invoice_id
        except (ValueError, binascii.Error) as error:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="cursor: not a cursor this API returned"
            ) from error
