import secrets

from app.shared.configuration import PUBLIC_ID_RANDOM_PART_LENGTH


def generate_public_id(prefix: str) -> str:
    """Random public ids: a prefix plus 22 base58 characters (about 129 bits), never sequential."""
    return prefix + "".join(
        secrets.choice("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
        for _ in range(PUBLIC_ID_RANDOM_PART_LENGTH)
    )
