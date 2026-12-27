import hashlib


class SecretTokenHasher:
    """Hashes a session, API or enrollment link token to the SHA-256 hex its row stores; the token itself is never
    stored."""

    def hash_secret_token(self, token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
