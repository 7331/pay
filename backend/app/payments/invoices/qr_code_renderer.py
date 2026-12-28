import io

import segno


class QrCodeRenderer:
    """Draws a payment URI or an address as a QR code."""

    def render_svg(self, text: str) -> str:
        buffer = io.BytesIO()
        segno.make(text, error="m").save(buffer, kind="svg", scale=8, border=2, xmldecl=False, svgns=True)
        return buffer.getvalue().decode()
