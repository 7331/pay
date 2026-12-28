"""ip-api.com's record, only the fields sign-up screening asks for."""

from pydantic import BaseModel, ConfigDict, Field

from app.infrastructure.ip_api.enums import IpApiFailureKind


class IpApiRecord(BaseModel):
    """The two fields that say whether a lookup worked. Any JSON object is one: both are typed ``object`` because a wrong
    type in either is a failed lookup of its own kind, not an unreadable body."""

    model_config = ConfigDict(frozen=True)

    status: object = None
    message: object = None


class IpAddressReputation(BaseModel):
    """``proxy`` covers proxies, VPNs and Tor exits; ``hosting`` covers data centres (https://members.ip-api.com/docs/json)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    proxy: bool
    hosting: bool
    # ISO 3166-1 alpha-2; empty when ip-api has none.
    country_code: str = Field(default="", alias="countryCode")


class IpApiFailure(BaseModel):
    """ip-api.com was unreachable, rejected the key, answered another non-2xx status or a non-success record, or sent
    an unreadable body."""

    model_config = ConfigDict(frozen=True)

    kind: IpApiFailureKind
    # The ``message`` of ip-api's ``fail`` record (fixed vendor text such as ``invalid/expired key, renew at
    # https://members.ip-api.com/order``), with the key and the looked-up address redacted, so it may be logged and
    # shown to the operator; None when the body had none.
    ip_api_message: str | None = None
