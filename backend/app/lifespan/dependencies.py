"""Hands each request the process's ``APIResources`` and one database transaction, committed when the route returns and
rolled back when it raises. ``scope="function"`` commits before the response is sent, so you never get an answer about a
write that is not saved yet."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Scope

from app.lifespan.resources import APIResources
from app.shared.request import RequestReader


def resources_of(connection_scope: Scope) -> APIResources:
    """The API process's resources, from the lifespan state the server copies into each connection's scope."""
    return connection_scope["state"]["resources"]


def get_resources(request: Request) -> APIResources:
    return resources_of(request.scope)


ResourcesDependency = Annotated[APIResources, Depends(get_resources)]


def get_client_ip_address(request: Request, *, resources: ResourcesDependency) -> str:
    return RequestReader().read_client_ip_address(request, trusted_proxy_addresses=resources.trusted_proxy_addresses)


ClientIPAddressDependency = Annotated[str, Depends(get_client_ip_address)]


async def get_database_session(resources: ResourcesDependency) -> AsyncIterator[AsyncSession]:
    async with resources.database.session_factory() as session, session.begin():
        yield session


def get_redis(resources: ResourcesDependency) -> Redis:
    return resources.redis_client.client


DatabaseSession = Annotated[AsyncSession, Depends(get_database_session, scope="function")]
RedisDependency = Annotated[Redis, Depends(get_redis)]
