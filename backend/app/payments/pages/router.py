"""Answers every page with the app's one ``index.html``, and the app picks the page in the browser. An unknown path gets
it too, with a 404 status, so you see our not-found page and not JSON."""

from fastapi import APIRouter
from fastapi.responses import Response
from starlette.convertors import Convertor, register_url_convertor

from app.lifespan.dependencies import ResourcesDependency

# HEAD as well as GET: uptime checkers and link previews send HEAD. FastAPI's APIRoute does not add HEAD to a GET
# route the way Starlette's Route does; FileResponse then sends the same headers and no body (2026-10-09).
PAGE_METHODS = ["GET", "HEAD"]


class UnknownPagePathConvertor(Convertor[str]):
    """Any path except ``/api`` and ``/static`` and what is under them, so an unknown API route keeps its JSON 404 and
    the static mount keeps its files (https://www.starlette.io/routing/#path-parameters)."""

    regex = r"(?!(?:api|static)(?:/|$)).*"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


pages_router = APIRouter(tags=["pages"], include_in_schema=False)

register_url_convertor("unknown_page_path", UnknownPagePathConvertor())


@pages_router.api_route("/", methods=PAGE_METHODS)
# Any id, valid or not: the app asks the API and says "Can't show this invoice" for a truncated or unknown one, and the
# same for a quantity link (payments/payment_links).
@pages_router.api_route("/i/{invoice_reference}", methods=PAGE_METHODS)
@pages_router.api_route("/l/{payment_link_reference}", methods=PAGE_METHODS)
@pages_router.api_route("/new", methods=PAGE_METHODS)
@pages_router.api_route("/activity", methods=PAGE_METHODS)
@pages_router.api_route("/settings", methods=PAGE_METHODS)
# The passkey enrollment link (accounts/account_passkey_service.py); its token is in the fragment.
@pages_router.api_route("/enroll-passkey", methods=PAGE_METHODS)
@pages_router.api_route("/docs", methods=PAGE_METHODS)
async def serve_page(resources: ResourcesDependency) -> Response:
    return resources.page_service.build_page_response()


# Last on the last router included: the app's not-found page, with a 404 status for crawlers and link previews.
@pages_router.api_route("/{unknown_page_path:unknown_page_path}", methods=PAGE_METHODS)
async def serve_unknown_page(resources: ResourcesDependency) -> Response:
    return resources.page_service.build_page_response(status_code=404)
