import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

NONCE_BYTES = 12


class SealedBytesCipher:
    """Encrypts small secrets in the database with AES-256-GCM. Each user of it has its own ``info``, which gives it its
    own key from ``PAY_INVOICE_SALT_SEED`` (RFC 5869 section 3.2), and ties a value to its row, so a sealed value cannot
    be moved to another one. A database dump alone opens nothing."""

    def derive_sealing_key(self, invoice_salt_seed: SecretStr, *, info: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(
            bytes.fromhex(invoice_salt_seed.get_secret_value())
        )

    def seal_bytes(self, plaintext: bytes, *, associated_data: bytes, encryption_key: bytes) -> bytes:
        nonce = secrets.token_bytes(NONCE_BYTES)
        return nonce + AESGCM(encryption_key).encrypt(nonce, plaintext, associated_data)

    def open_sealed_bytes(self, sealed: bytes, *, associated_data: bytes, encryption_key: bytes) -> bytes | None:
        """The plaintext; None when the value does not open under this seed (the seed changed, or the row was tampered
        with)."""
        try:
            return AESGCM(encryption_key).decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], associated_data)
        except InvalidTag:
            return None
