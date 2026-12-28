"""The pages from the frontend's Vite build, frontend/dist (PLAN.md sections 7 and 10): every page route (``/``,
``/i/{anything}``, ``/l/{anything}``, ``/new``, ``/activity``, ``/settings``, ``/docs``, ``/enroll-passkey``) answers the one ``index.html`` and the app routes on the
client; any other path outside ``/api`` and ``/static`` answers it too, with 404, so the app's own not-found page shows
instead of JSON. ``/static/`` serves the build's assets and public files (Vite ``base: "/static/"``). The pages fetch
the JSON API."""

from fastapi import APIRouter
from fastapi.responses import Response
from starlette.convertors import register_url_convertor

from app.payments.pages.dependencies import AppPageResponderDependency
from app.payments.pages.unknown_page_path_convertor import UnknownPagePathConvertor

# HEAD as well as GET: uptime checkers and link previews send HEAD. FastAPI's APIRoute does not add HEAD to a GET
# route the way Starlette's Route does; FileResponse then sends the same headers and no body (2026-10-09).
PAGE_METHODS = ["GET", "HEAD"]

pages_router = APIRouter(tags=["pages"], include_in_schema=False)

register_url_convertor("unknown_page_path", UnknownPagePathConvertor())


@pages_router.api_route("/", methods=PAGE_METHODS)
async def serve_quick_invoice_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


# Any id, valid or not: the app asks the API and says "Can't show this invoice" for a truncated or unknown one.
@pages_router.api_route("/i/{invoice_reference}", methods=PAGE_METHODS)
async def serve_invoice_page(
    invoice_reference: str,  # noqa: ARG001  # the app reads it
    *,
    app_page_responder: AppPageResponderDependency,
) -> Response:
    return app_page_responder.build_page_response()


# A quantity link (payments/payment_links), any id like /i/: the app says it can't show an unknown one.
@pages_router.api_route("/l/{payment_link_reference}", methods=PAGE_METHODS)
async def serve_payment_link_page(
    payment_link_reference: str,  # noqa: ARG001  # the app reads it
    *,
    app_page_responder: AppPageResponderDependency,
) -> Response:
    return app_page_responder.build_page_response()


@pages_router.api_route("/new", methods=PAGE_METHODS)
async def serve_new_invoice_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


@pages_router.api_route("/activity", methods=PAGE_METHODS)
async def serve_account_activity_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


@pages_router.api_route("/settings", methods=PAGE_METHODS)
async def serve_account_settings_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


# The passkey enrollment link (accounts/passkey_enrollment_link_service.py); its token is in the fragment.
@pages_router.api_route("/enroll-passkey", methods=PAGE_METHODS)
async def serve_passkey_enrollment_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


@pages_router.api_route("/docs", methods=PAGE_METHODS)
async def serve_developer_docs_page(app_page_responder: AppPageResponderDependency) -> Response:
    return app_page_responder.build_page_response()


# Last on the last router included: the app's not-found page, with a 404 status for crawlers and link previews.
@pages_router.api_route("/{unknown_page_path:unknown_page_path}", methods=PAGE_METHODS)
async def serve_unknown_page(
    unknown_page_path: str,  # noqa: ARG001  # the app shows the path
    *,
    app_page_responder: AppPageResponderDependency,
) -> Response:
    return app_page_responder.build_page_response(status_code=404)
