"""The API process: ``uvicorn app.main:app``. Importing it reads only the log level; the lifespan opens everything
else, so a missing setting fails the start, not a request."""

from fastapi import FastAPI

from app.config import LoggingSettings
from app.lifespan.lifespan import ApiLifespan
from app.openapi_contract import OpenApiContract
from app.payments.account_events.router import account_events_router
from app.payments.account_webhooks.router import account_webhooks_router
from app.payments.accounts.router import accounts_router
from app.payments.chains.router import chains_router
from app.payments.invoice_schedules.router import invoice_schedules_router
from app.payments.invoices.monero_wallet_router import monero_wallet_router
from app.payments.invoices.router import invoices_router
from app.payments.pages.revalidated_static_files import RevalidatedStaticFiles
from app.payments.pages.router import pages_router
from app.payments.pages.sandbox_page_reader import FRONTEND_BUILD_DIRECTORY
from app.payments.payment_links.router import payment_links_router
from app.payments.price_quotes.router import price_quotes_router
from app.payments.static_deposit_addresses.router import static_deposit_addresses_router
from app.rate_limit_middleware import RateLimitRequestsMiddleware
from app.request_log_middleware import RequestLogMiddleware
from app.shared.correlation import ServerMintedCorrelationIdMiddleware
from app.shared.exception_handlers import ExceptionHandlers
from app.shared.logging_configurator import LoggingConfigurator
from app.shared.path_params import API_PREFIX
from app.unhandled_error_middleware import UnhandledErrorMiddleware


class ApiApplicationBuilder:
    async def read_health(self) -> dict[str, str]:
        """200 while the process runs; checks nothing else."""
        return {"status": "ok"}

    def build_application(self) -> FastAPI:
        LoggingConfigurator().configure_logging(LoggingSettings().log_level)
        openapi_contract = OpenApiContract()
        # The OpenAPI document is not served; tools/dump_openapi.py writes it out.
        application = FastAPI(
            title="pay-7331",
            lifespan=ApiLifespan().run_lifespan,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            generate_unique_id_function=openapi_contract.name_operation_after_handler,
        )
        # HEAD for uptime checkers; the server sends no body for it (2026-10-09). Left out of the OpenAPI document: one
        # handler on two methods would give two operations one id.
        application.add_api_route(
            f"{API_PREFIX}/health", self.read_health, methods=["GET", "HEAD"], include_in_schema=False
        )
        for domain_router in (
            invoices_router,
            monero_wallet_router,
            payment_links_router,
            static_deposit_addresses_router,
            invoice_schedules_router,
            account_events_router,
            accounts_router,
            chains_router,
            price_quotes_router,
            account_webhooks_router,
            pages_router,
        ):
            application.include_router(domain_router)
        # check_dir=False: a checkout without a build still starts; /static/ then answers 404.
        static_files = RevalidatedStaticFiles(directory=FRONTEND_BUILD_DIRECTORY, check_dir=False)
        application.mount("/static", static_files, name="static")
        # Added last runs first: the correlation id is set before the request line, the unhandled-error answer and the
        # rate limiter run.
        application.add_middleware(RateLimitRequestsMiddleware)
        application.add_middleware(UnhandledErrorMiddleware)
        application.add_middleware(RequestLogMiddleware)
        application.add_middleware(ServerMintedCorrelationIdMiddleware)
        ExceptionHandlers().register_exception_handlers(application)
        openapi_contract.install_openapi_contract(application)
        return application


app = ApiApplicationBuilder().build_application()
