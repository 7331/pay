from pydantic import SecretStr

from app.shared.sealed_bytes_cipher import SealedBytesCipher

PRIVATE_VIEW_KEY_ENCRYPTION_KEY_INFO = b"pay-7331 account monero private view key encryption v1"


class MoneroViewKeyCipher:
    """The private view key at rest (PLAN.md section 14): sealed like a webhook secret
    (``app.shared.sealed_bytes_cipher``) under its own ``info``, with ``account_id|chain_key|primary_address`` as
    associated data, so a sealed view key opens only on its own row: it cannot be moved to another account, chain or
    address."""

    def __init__(self) -> None:
        self.sealed_bytes_cipher = SealedBytesCipher()

    def derive_encryption_key(self, invoice_salt_seed: SecretStr) -> bytes:
        return self.sealed_bytes_cipher.derive_sealing_key(invoice_salt_seed, info=PRIVATE_VIEW_KEY_ENCRYPTION_KEY_INFO)

    def build_associated_data(self, *, account_id: int, chain_key: str, primary_address: str) -> bytes:
        return f"{account_id}|{chain_key}|{primary_address}".encode()

    def seal_private_view_key(
        self,
        private_view_key: SecretStr,
        *,
        account_id: int,
        chain_key: str,
        primary_address: str,
        encryption_key: bytes,
    ) -> bytes:
        return self.sealed_bytes_cipher.seal_bytes(
            private_view_key.get_secret_value().encode(),
            associated_data=self.build_associated_data(
                account_id=account_id, chain_key=chain_key, primary_address=primary_address
            ),
            encryption_key=encryption_key,
        )

    def open_private_view_key(
        self,
        sealed_private_view_key: bytes,
        *,
        account_id: int,
        chain_key: str,
        primary_address: str,
        encryption_key: bytes,
    ) -> SecretStr:
        """Raises when the key does not open under this seed (the seed changed, or the row was tampered with): no
        subaddress can be derived until that is fixed."""
        opened_private_view_key = self.sealed_bytes_cipher.open_sealed_bytes(
            sealed_private_view_key,
            associated_data=self.build_associated_data(
                account_id=account_id, chain_key=chain_key, primary_address=primary_address
            ),
            encryption_key=encryption_key,
        )
        if opened_private_view_key is None:
            raise RuntimeError("the sealed value does not open under this seed")
        return SecretStr(opened_private_view_key.decode())
