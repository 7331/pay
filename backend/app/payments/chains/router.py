"""``GET /api/v1/chains``: chains, assets, decimals and explorer URLs, so pages derive nothing by hand, and each coin's
logo."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.lifespan.dependencies import ResourcesDependency
from app.payments.chains.coin_logo_service import CoinLogoService, find_image_media_type
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.models import ChainListResponse
from app.payments.chains.service import ChainsService
from app.shared.configuration import API_PREFIX
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import describe_error_responses

chains_router = APIRouter(prefix=API_PREFIX, tags=["chains"])


def get_chains_service(*, resources: ResourcesDependency) -> ChainsService:
    return resources.invoice_wiring.chains_service


def get_heartbeat_service(*, resources: ResourcesDependency) -> WatcherHeartbeatService:
    return WatcherHeartbeatService(resources.redis_client.client)


def get_coin_logo_service(*, resources: ResourcesDependency) -> CoinLogoService:
    return resources.coin_logo_service


ChainsServiceDependency = Annotated[ChainsService, Depends(get_chains_service)]
HeartbeatServiceDependency = Annotated[WatcherHeartbeatService, Depends(get_heartbeat_service)]
CoinLogoServiceDependency = Annotated[CoinLogoService, Depends(get_coin_logo_service)]


class ImageResponse(Response):
    """A PNG, JPEG or WebP image: named here for the OpenAPI document, and by its own type in each answer."""

    media_type = "image/*"


@chains_router.get("/chains")
async def list_chains(
    *,
    chains_service: ChainsServiceDependency,
    heartbeat_service: HeartbeatServiceDependency,
    resources: ResourcesDependency,
) -> ChainListResponse:
    """Every chain a new invoice can go to, whether it works right now, its coins and the ones a new invoice starts with
    ticked."""
    return await chains_service.present_chain_list_response(
        heartbeat_service=heartbeat_service, public_base_url=resources.invoice_wiring.public_base_url
    )


@chains_router.get(
    "/coin-logos/{coingecko_id}",
    response_class=ImageResponse,
    responses=describe_error_responses(ChainErrorCode.COIN_LOGO_NOT_FOUND, RequestErrorCode.SERVICE_UNAVAILABLE),
)
async def read_coin_logo(coingecko_id: str, *, coin_logo_service: CoinLogoServiceDependency) -> ImageResponse:
    """The image a coin's `logo_url` points at. 503 while it is not here yet: show the coin's symbol then."""
    logo = await coin_logo_service.read_logo(coingecko_id)
    return ImageResponse(
        content=logo,
        media_type=find_image_media_type(logo),
        headers={"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff"},
    )
