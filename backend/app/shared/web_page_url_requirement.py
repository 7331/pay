from urllib.parse import urlsplit

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema


class WebPageUrlRequirement:
    """Annotates a string that must be an http(s) URL with a host: a page's link to it can never run script
    (``javascript:``, ``data:``)."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[str], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(self.require_web_page_url, schema=handler(source_type))

    def require_web_page_url(self, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise ValueError("must be an https:// or http:// URL with a host")
        return value
