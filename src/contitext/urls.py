"""Validation shared by explicit remote server and client configuration."""
from urllib.parse import urlsplit


def secure_url(value: str) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('invalid remote URL')
    parsed = urlsplit(value)
    try:
        parsed.port
    except ValueError:
        raise ValueError('invalid remote URL port') from None
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.scheme not in {'https', 'http'}
            or parsed.scheme == 'http' and parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}):
        raise ValueError('use an HTTPS URL without credentials, query or fragment (HTTP is loopback-only)')
    # Issuers and resource identifiers require exact string comparison.
    return value
