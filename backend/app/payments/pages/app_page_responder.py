from fastapi.responses import FileResponse, Response

from app.payments.pages.revalidated_static_files import PAGE_SECURITY_HEADERS
from app.payments.pages.sandbox_page_reader import FRONTEND_PAGE_PATH
from app.shared.errors import NotFoundError

PAGE_HEADERS = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}


class AppPageResponder:
    """Answers a page route with the frontend's one ``index.html``, on the sandbox the marked copy made at startup."""

    def __init__(self, *, sandbox: bool, sandbox_page_html: bytes | None) -> None:
        self.sandbox = sandbox
        self.sandbox_page_html = sandbox_page_html

    def build_page_response(self, *, status_code: int = 200) -> Response:
        # A sandbox started without a built frontend never serves the unmarked page, even if one appears later.
        if not FRONTEND_PAGE_PATH.is_file() or (self.sandbox and self.sandbox_page_html is None):
            raise NotFoundError("the frontend is not built into this deployment")
        if self.sandbox_page_html is not None:
            return Response(
                self.sandbox_page_html, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS
            )
        return FileResponse(FRONTEND_PAGE_PATH, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS)
