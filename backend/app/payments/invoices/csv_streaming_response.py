from fastapi.responses import StreamingResponse


class CsvStreamingResponse(StreamingResponse):
    """CSV text, streamed; Starlette adds ``charset=utf-8`` to the header of a ``text/`` type."""

    media_type = "text/csv"
