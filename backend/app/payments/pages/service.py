from http import HTTPStatus

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from app.payments.pages.revalidated_static_files import FRONTEND_BUILD_DIRECTORY, PAGE_SECURITY_HEADERS
from app.shared.enums import RequestErrorCode

FRONTEND_PAGE_PATH = FRONTEND_BUILD_DIRECTORY / "index.html"
# The sandbox marks its page with a meta tag the app reads before it renders
# (frontend/src/lib/deployment_mode.ts), so the banner needs no request and no inline script (the CSP allows none).
SANDBOX_PAGE_MARKER = '<meta name="pay-deployment" content="sandbox" />'
PAGE_HEADERS = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}


class PageService:
    """Answers a page route with the frontend's one ``index.html``. On the sandbox that is the marked copy, made at the
    first page request that finds the page built and kept for the life of the process."""

    def __init__(self, *, sandbox: bool) -> None:
        self.sandbox = sandbox
        self.sandbox_page_html: bytes | None = None

    def build_page_response(self, *, status_code: int = 200) -> Response:
        if not FRONTEND_PAGE_PATH.is_file():
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=RequestErrorCode.NOT_FOUND)
        if not self.sandbox:
            return FileResponse(
                FRONTEND_PAGE_PATH, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS
            )
        if self.sandbox_page_html is None:
            page_html = FRONTEND_PAGE_PATH.read_text()
            if "</head>" not in page_html:
                raise RuntimeError(f"{FRONTEND_PAGE_PATH} has no </head> to put the sandbox marker before")
            self.sandbox_page_html = page_html.replace("</head>", f"    {SANDBOX_PAGE_MARKER}\n  </head>", 1).encode()
        return Response(self.sandbox_page_html, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS)
