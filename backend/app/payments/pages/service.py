from http import HTTPStatus

from fastapi import HTTPException
from fastapi.responses import FileResponse

from app.payments.pages.revalidated_static_files import FRONTEND_BUILD_DIRECTORY, PAGE_SECURITY_HEADERS
from app.shared.enums import RequestErrorCode

FRONTEND_PAGE_PATH = FRONTEND_BUILD_DIRECTORY / "index.html"
PAGE_HEADERS = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}


class PageService:
    """Answers a page route with the frontend's one ``index.html``."""

    def build_page_response(self, *, status_code: int = 200) -> FileResponse:
        if not FRONTEND_PAGE_PATH.is_file():
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=RequestErrorCode.NOT_FOUND)
        return FileResponse(FRONTEND_PAGE_PATH, status_code=status_code, media_type="text/html", headers=PAGE_HEADERS)
