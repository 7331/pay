from fastapi import Response


class SvgImageResponse(Response):
    """An SVG image: its media type set on the class, so the OpenAPI document names it
    (https://fastapi.tiangolo.com/advanced/custom-response/)."""

    media_type = "image/svg+xml"
