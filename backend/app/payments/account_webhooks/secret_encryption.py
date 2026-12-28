"""Seals webhook secrets and Discord tokens in the database. We must read them back to sign and send, so a hash is not
enough. Each kind has its own key from ``PAY_INVOICE_SALT_SEED`` and a sealed value opens only on its own account's row,
so a database dump alone opens nothing."""

import base64
import secrets

from pydantic import SecretStr

from app.shared.sealed_bytes_cipher import SealedBytesCipher

WEBHOOK_SECRET_PREFIX = "whsec_"  # noqa: S105  # the format prefix, not a secret
# Standard Webhooks: symmetric secrets of 24 to 64 bytes, base64 after `whsec_`
# (https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md).
WEBHOOK_SECRET_BYTES = 32
ENCRYPTION_KEY_INFO = b"pay-7331 account webhook secret encryption v1"
DISCORD_WEBHOOK_TOKEN_ENCRYPTION_KEY_INFO = b"pay-7331 account discord webhook token encryption v1"


class AccountWebhookSecretCipher:
    """Makes webhook secrets, and seals and opens them and Discord webhook tokens under the key given."""

    def __init__(self) -> None:
        self.sealed_bytes_cipher = SealedBytesCipher()

    def generate_webhook_secret(self) -> SecretStr:
        return SecretStr(WEBHOOK_SECRET_PREFIX + base64.b64encode(secrets.token_bytes(WEBHOOK_SECRET_BYTES)).decode())

    def derive_webhook_secret_encryption_key(self, invoice_salt_seed: SecretStr) -> bytes:
        return self.sealed_bytes_cipher.derive_sealing_key(invoice_salt_seed, info=ENCRYPTION_KEY_INFO)

    def derive_discord_webhook_token_encryption_key(self, invoice_salt_seed: SecretStr) -> bytes:
        """The key ``seal_webhook_secret`` and ``open_webhook_secret`` take for a Discord webhook token."""
        return self.sealed_bytes_cipher.derive_sealing_key(
            invoice_salt_seed, info=DISCORD_WEBHOOK_TOKEN_ENCRYPTION_KEY_INFO
        )

    def seal_webhook_secret(self, webhook_secret: SecretStr, *, account_id: int, encryption_key: bytes) -> bytes:
        return self.sealed_bytes_cipher.seal_bytes(
            webhook_secret.get_secret_value().encode(),
            associated_data=str(account_id).encode(),
            encryption_key=encryption_key,
        )

    def open_webhook_secret(self, sealed_secret: bytes, *, account_id: int, encryption_key: bytes) -> SecretStr | None:
        """None when the secret does not open under this seed."""
        opened_secret = self.sealed_bytes_cipher.open_sealed_bytes(
            sealed_secret, associated_data=str(account_id).encode(), encryption_key=encryption_key
        )
        return SecretStr(opened_secret.decode()) if opened_secret is not None else None
