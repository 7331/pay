class SealedBytesUnreadableError(Exception):
    """A sealed value that does not open under this seed (the seed changed, or the row was tampered with)."""
