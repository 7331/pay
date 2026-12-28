from pydantic import SecretStr


class BearerApiTokenReader:
    """Reads the bearer token of an ``Authorization`` header, before anything checks it."""

    def read_bearer_api_token(self, authorization_header: str | None) -> SecretStr | None:
        """The token of an ``Authorization: Bearer ...`` header (the scheme matches case-insensitively, RFC 6750
        section 2.1 and RFC 9110 section 11.1); None for no header or another scheme."""
        if authorization_header is None:
            return None
        scheme, _, credentials = authorization_header.strip().partition(" ")
        if scheme.lower() != "bearer":
            return None
        return SecretStr(credentials.strip())
