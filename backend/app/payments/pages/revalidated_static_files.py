import os
from os import PathLike
from pathlib import Path
from typing import override

from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

# backend/app/payments/pages -> the repository root; the image keeps the same layout. `pnpm build` in frontend/ (or the
# image's node stage) writes it.
# constant: the static mount in main.py and the pages have to serve the same build from one path
FRONTEND_BUILD_DIRECTORY = Path(__file__).resolve().parents[4] / "frontend" / "dist"
# constant: a page and a static file are both pages to a browser and have to carry the same protection
PAGE_SECURITY_HEADERS = {
    # Scripts only from this origin (no inline script, so no javascript: URL runs), no framing (2026-10-09).
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class RevalidatedStaticFiles(StaticFiles):
    """Serves ``/static`` so that a deploy's pages and scripts change together: browsers check every file again, except
    the build assets, whose names change with their content. Every file also has the pages' security headers, because
    ``/static/index.html`` is the app itself and an SVG opened on its own is a page too."""

    @override
    def file_response(
        self, full_path: PathLike[str] | str, stat_result: os.stat_result, scope: Scope, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        # Vite names every built script, style and font after a hash of its content under `assets/` (its default
        # `build.assetsDir`, https://vite.dev/config/build-options#build-assetsdir), so such a name never changes content.
        is_hashed_build_asset = Path(full_path).resolve().is_relative_to(FRONTEND_BUILD_DIRECTORY / "assets")
        # A year without revalidating
        # (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cache-Control#immutable).
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if is_hashed_build_asset else "no-cache"
        )
        response.headers.update(PAGE_SECURITY_HEADERS)
        return response
