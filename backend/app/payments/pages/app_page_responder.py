from http import HTTPStatus

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from app.payments.pages.revalidated_static_files import PAGE_SECURITY_HEADERS
from app.payments.pages.sandbox_page_reader import FRONTEND_PAGE_PATH, SandboxPageReader
from app.shared.enums import RequestErrorCode

PAGE_HEADERS = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}


class AppPageResponder:
    """Answers a page route with the frontend's one ``index.html``, on the sandbox the marked copy."""

    def __init__(self, *, sandbox: bool, sandbox_page_reader: SandboxPageReader) -> None:
        self.sandbox = sandbox
        self.sandbox_page_reader = sandbox_page_reader

    def build_page_response(self, *, status_code: int = 200) -> Response:
        if not FRONTEND_PAGE_PATH.is_file():
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=RequestErrorCode.NOT_FOUND)
        if self.sandbox:
            return Response(
                self.sandbox_page_reader.read_sandbox_page_html(FRONTEND_PAGE_PATH),
                status_code=status_code,
                media_type="text/html",
                headers=PAGE_HEADERS,
            )
        return FileResponse(FRONTEND_PAGE_PATH, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS)
