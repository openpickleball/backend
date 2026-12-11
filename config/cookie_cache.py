"""No publicly cacheable response carries a cookie (#578, ADR 0129).

A view may mark its response ``Cache-Control: public`` because its body is
the same for every caller (the OpenAPI document, the public Organizer
listing). Middleware can still add a cookie to that response afterwards:
the session lifetime refresh re-sends a signed-in session's cookie, the
session middleware expires an unknown or ended one, and the CSRF
middleware may set its token. A shared cache that stored such a
response would replay the cookie to every other caller, signing them in
as someone else or out.

This middleware comes before ``SessionMiddleware`` in ``MIDDLEWARE``, so
it sees the response after every cookie is set. When the response sets
or deletes any cookie, ``public`` becomes ``private`` and the rest of
``Cache-Control`` (``max-age``) is kept: the caller's own browser may
still reuse it.
"""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponseBase
from django.utils.cache import patch_cache_control


class PrivateWhenCookieMiddleware:
    """Turns ``public`` into ``private`` on a response that carries a cookie."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        if response.cookies and "public" in response.get("Cache-Control", "").lower():
            # Django drops "public" when it adds "private".
            patch_cache_control(response, private=True)
        return response
