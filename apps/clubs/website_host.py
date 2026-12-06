"""The stored website's host, for the verification request read (#470).

A pure parse with the standard library: no name is resolved, nothing is
sent, and nothing is logged. It is the host the stored URL names, not a
promise that the domain check accepts it (``verification_checks`` does
its own checks when it runs).
"""

import ipaddress
from urllib.parse import urlsplit


def stored_website_host(website: str) -> str | None:
    """The host of an ``https`` website, lowercased, with one trailing dot
    dropped. Null when there is no website, the scheme is not ``https``,
    the URL does not parse, the host is empty, or it is an IP literal."""
    if not website:
        return None
    try:
        parts = urlsplit(website)
    except ValueError:
        return None
    if parts.scheme.lower() != "https":
        return None
    # hostname is already lowercased, with an IPv6 literal's brackets gone.
    host = (parts.hostname or "").removesuffix(".")
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return None
