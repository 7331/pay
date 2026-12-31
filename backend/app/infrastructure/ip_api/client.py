"""Asks ip-api.com whether an address is a proxy or a data centre, and its country. We use only the paid endpoint, since
the free one is plain HTTP and allows 45 requests a minute. The answer's body is read before its status, because an
expired key is a 403 whose body says why, and the prepaid key expires without notice."""

import re

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError
from pydantic_core import from_json

from app.infrastructure.ip_api.enums import IPAPIFailureKind
from app.infrastructure.ip_api.models import IPAddressReputation, IPAPIFailure

# ``message`` is "included only when status is fail" (https://ip-api.com/docs/api:json).
REPUTATION_FIELDS = "status,message,countryCode,proxy,hosting"
LOOKUP_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
# The failure messages that are about the key, not the address: "What error message can be returned for a failed
# request?" (https://members.ip-api.com/faq).
KEY_REJECTION_MESSAGE_PREFIXES = (
    "invalid/expired key",
    "no API key supplied",
    "Origin restriction",
    "IP range restriction",
    "Calling IP restriction",
)
KEY_REJECTION_HTTP_STATUSES = frozenset({401, 403})
IP_API_MESSAGE_MAXIMUM_LENGTH = 160
IP_API_MESSAGE_REDACTION = "[redacted]"


class IPAPIRecord(BaseModel):
    """The two fields that say whether a lookup worked. Any JSON object is one: both are typed ``object`` because a wrong
    type in either is a failed lookup of its own kind, not an unreadable body."""

    model_config = ConfigDict(frozen=True)

    status: object = None
    message: object = None


class IPAPIClient:
    """ip-api.com pro: whether one IP is a proxy, VPN or hosting address, and its country."""

    def __init__(self, *, http_client: httpx.AsyncClient, api_key: SecretStr) -> None:
        self.http_client = http_client
        self.api_key = api_key

    def read_redacted_message(self, record: IPAPIRecord, *, ip_address: str) -> str:
        """The ``message`` of ip-api's ``fail`` record, empty when it has none, safe to log: the key and the looked-up
        address replaced (neither is in ip-api's fixed texts, but a body is not ours to trust), control characters
        dropped, length capped."""
        match record.message:
            case str() as message:
                pass
            case _:
                return ""
        for secret_text in (self.api_key.get_secret_value(), ip_address):
            if secret_text:
                message = message.replace(secret_text, IP_API_MESSAGE_REDACTION)
        message = re.sub(r"[\x00-\x1f\x7f]", " ", message).strip()
        return message[:IP_API_MESSAGE_MAXIMUM_LENGTH]

    async def read_ip_address_reputation(self, ip_address: str) -> IPAddressReputation | IPAPIFailure:
        """Whether the address is a proxy or a data centre, and its country. ``ip_address`` goes into the URL as it is,
        so pass only an address you have parsed. A failed lookup answers an ``IPAPIFailure``, which never holds the key
        or the address."""
        try:
            response = await self.http_client.get(
                f"https://pro.ip-api.com/json/{ip_address}",
                params={"key": self.api_key.get_secret_value(), "fields": REPUTATION_FIELDS},
                timeout=LOOKUP_TIMEOUT,
            )
        except httpx.HTTPError:
            return IPAPIFailure(kind=IPAPIFailureKind.UNREACHABLE)
        try:
            body: object = from_json(response.content)
        except ValueError:
            body = None
        try:
            record = IPAPIRecord.model_validate(body)
        except ValidationError:
            record = None
        ip_api_message = self.read_redacted_message(record, ip_address=ip_address) if record is not None else ""
        if response.status_code in KEY_REJECTION_HTTP_STATUSES or ip_api_message.startswith(
            KEY_REJECTION_MESSAGE_PREFIXES
        ):
            return IPAPIFailure(kind=IPAPIFailureKind.KEY_REJECTED, ip_api_message=ip_api_message)
        if not response.is_success:
            return IPAPIFailure(kind=IPAPIFailureKind.HTTP_STATUS, ip_api_message=ip_api_message)
        if record is None:
            return IPAPIFailure(kind=IPAPIFailureKind.UNREADABLE)
        if record.status != "success":
            return IPAPIFailure(kind=IPAPIFailureKind.NO_RECORD, ip_api_message=ip_api_message)
        try:
            return IPAddressReputation.model_validate(body)
        except ValidationError:
            return IPAPIFailure(kind=IPAPIFailureKind.UNREADABLE)
