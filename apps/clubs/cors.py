"""CORS for the public Organizer listing (#539, ADR 0124).

The openpb.org site reads ``list_listed_organizers`` from the browser.
This receiver of corsheaders' ``check_request_enabled`` signal answers
True only for a GET, or a preflight for one, of exactly
the listing path, from exactly one of ``ORGANIZER_LISTING_ORIGINS``.
corsheaders then sends that origin back on that request alone; every
other path, method, and origin keeps the rules of ``CORS_ALLOWED_ORIGINS``
(CLAUDE.md, Settings). Credentials stay off.
"""

from typing import Any, Final

from django.conf import settings
from django.http import HttpRequest

# The path of list_listed_organizers (a test pins it to the operation).
LISTING_PATH: Final = "/api/v1/organizers/listing"
# The operation answers GET only (HEAD is a 405, as on every operation).
_READS: Final = frozenset({"GET"})


def allow_listing_origin(sender: Any, request: HttpRequest, **kwargs: Any) -> bool:
    """True for a read of the listing from an openpb.org origin."""
    if request.path_info != LISTING_PATH:
        return False
    if request.headers.get("origin") not in settings.ORGANIZER_LISTING_ORIGINS:
        return False
    if request.method == "OPTIONS":
        return request.headers.get("access-control-request-method") in _READS
    return request.method in _READS
