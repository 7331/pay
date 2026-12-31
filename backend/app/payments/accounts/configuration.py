from datetime import timedelta

# `__Host-`: the browser takes it only with Secure, Path=/ and no Domain, so no subdomain can set or shadow it
# (https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#cookie_prefixes).
ACCOUNT_SESSION_COOKIE_NAME = "__Host-pay_account_session"
ACCOUNT_SESSION_LIFETIME = timedelta(days=30)
SUPPORT_CONTACT_MAXIMUM_LENGTH = 200
