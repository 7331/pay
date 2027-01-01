"""Answers a page route with the frontend's one ``index.html``."""

from http import HTTPStatus

from fastapi import HTTPException
from fastapi.responses import FileResponse

from app.payments.pages.revalidated_static_files import FRONTEND_BUILD_DIRECTORY, PAGE_SECURITY_HEADERS
from app.shared.enums import RequestErrorCode


def build_page_response(*, status_code: int = 200) -> FileResponse:
    if not (page_path := FRONTEND_BUILD_DIRECTORY / "index.html").is_file():
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=RequestErrorCode.NOT_FOUND)
    return FileResponse(
        page_path,
        status_code=status_code,
        media_type="text/html",
        headers={"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS},
    )
