from urllib.parse import urlsplit

from app.payments.accounts.models import RelyingParty


class RelyingPartyBuilder:
    """Builds the WebAuthn relying party from the public base URL: its host is the RP id, its origin the only one
    accepted."""

    def build_relying_party(self, public_base_url: str) -> RelyingParty:
        parts = urlsplit(public_base_url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("PAY_PUBLIC_BASE_URL must be an http(s) origin")
        return RelyingParty(
            relying_party_id=parts.hostname,
            expected_origin=f"{parts.scheme}://{parts.netloc}".lower(),
        )
