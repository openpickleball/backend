"""No cookie in or out on an embed path (issue #96, ADR 0140).

The rating card sits on other websites, and a browser may still send
OPEN's cookies with it (``SameSite=Lax`` keeps them out of a cross-site
frame, but not of a frame on a sibling ``openpb.org`` host). The later
middleware would then act on them: ``SessionLifetimeMiddleware`` refreshes a
signed-in session on any request, and ``SessionMiddleware`` deletes a
cookie it does not know. So this middleware, right before
``SessionMiddleware``, takes the cookies off the request, and no later
middleware or view can read, refresh, or delete one.
"""

from collections.abc import Callable
from typing import Final

from django.http import HttpRequest, HttpResponseBase

EMBED_PREFIX: Final = "/embed/"


def _drop_vary_cookie(response: HttpResponseBase) -> None:
    """The answer never depends on a cookie, so caches need no ``Vary`` on it.

    Looking for a signed-in session adds it, even with no cookie.
    """
    names = [name.strip() for name in response.get("Vary", "").split(",")]
    kept = [name for name in names if name and name.lower() != "cookie"]
    if kept:
        response["Vary"] = ", ".join(kept)
    elif "Vary" in response:
        del response["Vary"]


class EmbedCookiesMiddleware:
    """Takes every cookie off a request under ``/embed/``."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if not request.path_info.startswith(EMBED_PREFIX):
            return self.get_response(request)
        request.META.pop("HTTP_COOKIE", None)
        request.COOKIES = {}
        response = self.get_response(request)
        _drop_vary_cookie(response)
        return response
