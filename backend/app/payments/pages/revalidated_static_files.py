import os
from os import PathLike
from pathlib import Path
from typing import override

from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from app.payments.pages.sandbox_page_reader import FRONTEND_BUILD_DIRECTORY

# Scripts only from this origin (no inline script, so no javascript: URL runs), no framing (2026-10-09).
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
PAGE_SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
# Vite names every built script, style and font after a hash of its content under `assets/` (its default
# `build.assetsDir`, https://vite.dev/config/build-options#build-assetsdir), so such a name never changes content.
HASHED_BUILD_ASSET_DIRECTORY = FRONTEND_BUILD_DIRECTORY / "assets"
# A year without revalidating (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cache-Control#immutable).
HASHED_BUILD_ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"


class RevalidatedStaticFiles(StaticFiles):
    """``/static`` with ``Cache-Control: no-cache`` (revalidate by ETag), so a deploy's pages and scripts change together,
    except the hashed build assets under ``/static/assets/``, which a browser keeps for a year: a new build names new
    files and the revalidated ``index.html`` points at them (2026-10-12). A Cloudflare cache rule bypasses the edge for
    ``pay.7331.org/static/``; the browser still follows this header.

    Every file here also carries the pages' security headers: ``/static/index.html`` is the app itself and must not be
    framed or run under a looser policy than ``/``, and an SVG opened directly is a document too. A response's CSP
    governs only the document or worker it creates (CSP Level 3, sections 4.1 and 4.2, "Integration with Fetch" and
    "Integration with HTML", https://www.w3.org/TR/CSP3/), not the page that loads a script, style or image, so the
    headers cost the assets nothing."""

    @override
    def file_response(
        self, full_path: PathLike[str] | str, stat_result: os.stat_result, scope: Scope, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        is_hashed_build_asset = Path(full_path).resolve().is_relative_to(HASHED_BUILD_ASSET_DIRECTORY)
        response.headers["Cache-Control"] = HASHED_BUILD_ASSET_CACHE_CONTROL if is_hashed_build_asset else "no-cache"
        response.headers.update(PAGE_SECURITY_HEADERS)
        return response
