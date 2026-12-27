"""The WebAuthn relying party, from ``PAY_PUBLIC_BASE_URL``: its host is the RP id (``pay.7331.org``; ``localhost``
locally, since an IP address cannot be one, https://www.w3.org/TR/webauthn-3/#rp-id) and its origin is the only one
accepted in clientDataJSON and, for cookie requests that change something, in the ``Origin`` header."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.accounts.models import RelyingParty
from app.payments.accounts.relying_party_builder import RelyingPartyBuilder

RELYING_PARTY_NAME = "pay-7331"


class AccountPasskeySettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")


@lru_cache
def read_relying_party() -> RelyingParty:
    return RelyingPartyBuilder().build_relying_party(AccountPasskeySettings().public_base_url)
