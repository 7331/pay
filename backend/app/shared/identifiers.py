import secrets

from app.shared.configuration import PUBLIC_ID_RANDOM_PART_LENGTH

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def generate_public_id(prefix: str) -> str:
    """Random public ids: a prefix plus 22 base58 characters (about 129 bits), never sequential."""
    return prefix + "".join(secrets.choice(BASE58_ALPHABET) for _ in range(PUBLIC_ID_RANDOM_PART_LENGTH))
