"""Checks a sign-up's IP address with ip-api, the only step we screen. When ip-api cannot answer
everyone gets in, unless ``PAY_SCREENING_FAIL_CLOSED`` is set. A rejected key leaves a marker in Redis that alerts the
operator, so screening never stays off unnoticed."""

from http import HTTPStatus
import ipaddress

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.ip_api.client import IPAPIClient
from app.infrastructure.ip_api.enums import IPAPIFailureKind
from app.infrastructure.ip_api.models import IPAddressReputation, IPAPIFailure
from app.payments.sign_up_screening.configuration import ScreeningSettings
from app.payments.sign_up_screening.enums import SignUpErrorCode
from app.payments.sign_up_screening.store import ScreeningStore
from app.shared.client_network import ClientNetworkHasher
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)


class SignUpScreeningService:
    def __init__(self, redis: Redis, *, ip_api_client: IPAPIClient | None, settings: ScreeningSettings) -> None:
        self.ip_api_client = ip_api_client
        self.store = ScreeningStore(client=redis)
        self.settings = settings
        self.blocked_country_codes = frozenset(
            code.strip().upper() for code in settings.screening_blocked_country_codes.split(",") if code.strip()
        )

    async def screen_client_ip_address(self, client_ip_address: str) -> None:
        """A 400 with a ``SignUpErrorCode`` for an address the flags block."""
        if (
            not self.settings.screening_fail_closed
            and not self.settings.screening_block_proxy
            and not self.settings.screening_block_hosting
            and not self.blocked_country_codes
        ):
            return
        try:
            address = ipaddress.ip_address(client_ip_address)
        except ValueError:
            reputation = None
        else:
            if not address.is_global:
                return
            reputation = await self.read_reputation(client_ip_address)
        if reputation is None:
            if self.settings.screening_fail_closed:
                raise HTTPException(
                    status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.SIGN_UP_SCREENING_UNAVAILABLE
                )
            return
        if self.settings.screening_block_proxy and reputation.proxy:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=SignUpErrorCode.SIGN_UP_VPN_NOT_ALLOWED)
        if self.settings.screening_block_hosting and reputation.hosting:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=SignUpErrorCode.SIGN_UP_DATA_CENTRE_NOT_ALLOWED
            )
        if reputation.country_code.upper() in self.blocked_country_codes:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=SignUpErrorCode.SIGN_UP_COUNTRY_NOT_ALLOWED)

    async def read_reputation(self, client_ip_address: str) -> IPAddressReputation | None:
        """ip-api's answer, cached by IP hash; None when ip-api cannot answer."""
        client_ip_hash = ClientNetworkHasher().hash_client_network(
            client_ip_address, salt=self.settings.ip_hash_salt.get_secret_value()
        )
        try:
            if (cached := await self.store.find_reputation(client_ip_hash)) is not None:
                return cached
        except RedisError:
            logger.warning("The screening verdict cache in Redis is unavailable")
        if self.ip_api_client is None:
            logger.warning(
                "ip-api lookup failed during sign-up screening",
                fail_closed=self.settings.screening_fail_closed,
                reason="no_ip_api_key",
            )
            return None
        match await self.ip_api_client.read_ip_address_reputation(client_ip_address):
            case IPAPIFailure() as failure:
                logger.warning(
                    "ip-api lookup failed during sign-up screening",
                    fail_closed=self.settings.screening_fail_closed,
                    reason=failure.kind.value,
                    ip_api_message=failure.ip_api_message,
                )
                if failure.kind is IPAPIFailureKind.KEY_REJECTED:
                    await self.mark_ip_api_key_rejected(failure.ip_api_message)
                return None
            case IPAddressReputation() as reputation:
                pass
        try:
            await self.store.write_reputation(client_ip_hash, reputation=reputation)
        except RedisError:
            logger.warning("The screening verdict cache in Redis is unavailable")
        return reputation

    async def mark_ip_api_key_rejected(self, ip_api_message: str) -> None:
        try:
            await self.store.write_ip_api_key_rejection(ip_api_message)
        except RedisError:
            logger.warning(
                "ip-api rejected the screening key, and Redis did not take the marker the operator alert reads"
            )

    async def find_recent_ip_api_key_rejection(self) -> str | None:
        """For the operator alert: ip-api's message of a rejection within the marker's lifetime ("" when it sent none),
        else None. Raises ``RedisError``."""
        return await self.store.find_ip_api_key_rejection()
