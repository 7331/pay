import re

from pydantic import SecretStr

from app.payments.invoices.request_value_requirement import RequestValueRequirement

# A private view key is 32 bytes, 64 hex characters (https://docs.getmonero.org/cryptography/asymmetric/private-key/).
PRIVATE_VIEW_KEY_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


class PrivateViewKeyRequirement(RequestValueRequirement[SecretStr]):
    """Annotates a Monero private view key: 64 hex characters."""

    def require(self, value: SecretStr) -> SecretStr:
        """Checked here, so the sidecar only ever sees a key of the right shape; the refusal never quotes the key."""
        if not PRIVATE_VIEW_KEY_PATTERN.fullmatch(value.get_secret_value()):
            raise ValueError("must be 64 hex characters")
        return value
