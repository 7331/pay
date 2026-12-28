from urllib.parse import urlsplit

from app.payments.accounts.models import RelyingParty

RELYING_PARTY_NAME = "pay-7331"


class RelyingPartyBuilder:
    """Builds the WebAuthn relying party from ``PAY_PUBLIC_BASE_URL``: its host is the RP id (``pay.7331.org``;
    ``localhost`` locally, since an IP address cannot be one, https://www.w3.org/TR/webauthn-3/#rp-id) and its origin
    is the only one accepted in clientDataJSON and, for cookie requests that change something, in the ``Origin``
    header."""

    def build_relying_party(self, public_base_url: str) -> RelyingParty:
        parts = urlsplit(public_base_url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("PAY_PUBLIC_BASE_URL must be an http(s) origin")
        return RelyingParty(
            relying_party_id=parts.hostname,
            expected_origin=f"{parts.scheme}://{parts.netloc}".lower(),
        )
