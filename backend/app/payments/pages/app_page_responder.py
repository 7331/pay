from fastapi.responses import FileResponse, Response

from app.payments.pages.revalidated_static_files import PAGE_SECURITY_HEADERS
from app.payments.pages.sandbox_page_reader import FRONTEND_PAGE_PATH, SandboxPageReader
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode

PAGE_HEADERS = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}


class AppPageResponder:
    """Answers a page route with the frontend's one ``index.html``, on the sandbox the marked copy."""

    def __init__(self, *, sandbox: bool, sandbox_page_reader: SandboxPageReader) -> None:
        self.sandbox = sandbox
        self.sandbox_page_reader = sandbox_page_reader

    def build_page_response(self, *, status_code: int = 200) -> Response:
        if not FRONTEND_PAGE_PATH.is_file():
            raise ApiRefusalBuilder().build(
                ApiErrorCode.NOT_FOUND, message="the frontend is not built into this deployment"
            )
        if self.sandbox:
            return Response(
                self.sandbox_page_reader.read_sandbox_page_html(FRONTEND_PAGE_PATH),
                status_code=status_code,
                media_type="text/html",
                headers=PAGE_HEADERS,
            )
        return FileResponse(FRONTEND_PAGE_PATH, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS)
