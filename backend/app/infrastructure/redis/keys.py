"""The namespaced key builder.

A namespace has either children or a variable tail, never both: every shape puts a constant leaf namespace
before its variable tail, so a caller-controlled tail cannot address another shape's keys.
"""

KEY_PREFIX = "pay"
KEY_SEPARATOR = ":"


class RedisKeyBuilder:
    """Builds every Redis key of this app under its one prefix."""

    def build(self, *parts: str | int) -> str:
        """A namespaced Redis key, for example ``RedisKeyBuilder().build("leaderboard", "v1", "top")``."""
        return KEY_SEPARATOR.join((KEY_PREFIX, *(str(part) for part in parts)))
