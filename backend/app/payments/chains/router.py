"""``GET /api/v1/chains``: chains, assets, decimals and explorer URLs, so pages derive nothing by hand."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.lifespan.dependencies import ResourcesDependency
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.models import ChainListResponse
from app.payments.chains.service import ChainsService
from app.shared.configuration import API_PREFIX

chains_router = APIRouter(prefix=API_PREFIX, tags=["chains"])


def get_chains_service(*, resources: ResourcesDependency) -> ChainsService:
    return resources.invoice_wiring.chains_service


def get_heartbeat_service(*, resources: ResourcesDependency) -> WatcherHeartbeatService:
    return WatcherHeartbeatService(resources.redis_client.client)


ChainsServiceDependency = Annotated[ChainsService, Depends(get_chains_service)]
HeartbeatServiceDependency = Annotated[WatcherHeartbeatService, Depends(get_heartbeat_service)]


@chains_router.get("/chains")
async def list_chains(
    *, chains_service: ChainsServiceDependency, heartbeat_service: HeartbeatServiceDependency
) -> ChainListResponse:
    """Every chain a new invoice can go to, whether it works right now, its coins and the ones a new invoice starts with
    ticked."""
    return await chains_service.present_chain_list_response(heartbeat_service=heartbeat_service)
