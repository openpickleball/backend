"""The provider callback URLs OPEN serves for social login (#176, ADR 0151).

allauth's provider URLs come in pairs: ``<id>_login``, a page that starts
a login with a GET, and ``<id>_callback``, where the provider sends the
browser back. OPEN starts every login from the headless redirect form
(``auth/provider/redirect``), so only the callbacks are served, under
``/_allauth/accounts/`` (``config/urls.py``). The dummy provider, which
only the tests install, has no callback: its ``dummy_authenticate`` form
stands in for one.

A callback counts against ``provider_callback`` in
``ACCOUNT_RATE_LIMITS``, per client IP, before anything else
(``_limited``). It then runs with no transaction of its own:
``apps.accounts.social_callback`` gives one to each step before and after
the provider is asked. A callback that another request of the same browser
overtook goes back to the web app too (``_overtaken``), and so does one
that the cache did not answer (``_unavailable``, #933).
"""

from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any

from allauth.core.internal import ratelimit
from allauth.core.internal.httpkit import add_query_params
from allauth.urls import build_provider_urlpatterns
from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.http import HttpResponseRedirect
from django.urls import URLPattern, URLResolver, include, path, re_path
from django.urls.resolvers import RoutePattern
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.social_callback import unread_session
from config import security_counts
from config.security_counts import Kind
from config.unavailable import CACHE_UNAVAILABLE, log_unavailable

if TYPE_CHECKING:
    from django.http import HttpRequest

# The URL names kept from allauth's provider URLs: every callback, and the
# dummy provider's stand-in for one.
_CALLBACK_SUFFIX = "_callback"
_DUMMY_CALLBACK = "dummy_authenticate"


def _kept(name: str | None) -> bool:
    return bool(name) and (
        str(name).endswith(_CALLBACK_SUFFIX) or name == _DUMMY_CALLBACK
    )


def _back_to_the_web_app(error: str) -> HttpResponseRedirect:
    """The web app's provider page with ``error``, for a callback that ends
    before allauth can say where the login came from."""
    page = settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"]
    return HttpResponseRedirect(add_query_params(page, {"error": error}))


def _overtaken(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view``, answering ``error=unknown`` when another request replaced
    or deleted this one's session (#177).

    A reload during the token exchange sends the callback twice, and a
    sign-out in another tab or a password change can end the session while
    the provider is asked. ``apps.accounts.social_callback`` then raises
    ``UpdateError`` and has written nothing. allauth's own save of the
    login's state raises ``SessionInterrupted`` for the same thing (#974).

    The session cookie is neither set nor deleted, even when the session
    was gone before the callback arrived: the browser may already hold the
    winning sign-in's.
    """

    @wraps(view)
    def overtaken(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        sent = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        # Evaluated here, with no lock held: the first read of the user can
        # delete the session (its password hash is stale).
        request.user.is_authenticated  # noqa: B018 - evaluates the lazy user
        session_key = request.session.session_key
        try:
            if sent and session_key is None:
                raise UpdateError
            return view(request, *args, **kwargs)
        except (UpdateError, SessionInterrupted):
            # Do not read the session after this.
            unread_session(request, session_key or sent)
            return _back_to_the_web_app("unknown")

    return overtaken


def _limited(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view`` behind the ``provider_callback`` limit (#177).

    Over the limit, the browser goes to the web app's provider page with
    ``error=rate_limited``: nothing is sent to the provider, nobody is
    signed in, and the login's state stays unused. The limit is here, not
    on the redirect form, because the callback is the request that makes
    OPEN wait for the provider.
    """

    @wraps(view)
    def limited(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        # allauth's public consume() never counts a GET, and a callback is
        # one, so this calls the function under it with limit_get.
        if not ratelimit.consume(
            request, app="allauth.account", action="provider_callback", limit_get=True
        ):
            # Its answer is a redirect, so the middleware sees no 429 (#816).
            security_counts.note(Kind.RATE_LIMITED, "provider_callback")
            return _back_to_the_web_app("rate_limited")
        return view(request, *args, **kwargs)

    return limited


def _unavailable(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view``, answering ``error=unknown`` when the cache does not answer
    (#933).

    The limit asks the cache before anything else, so a failure there means
    the provider is asked nothing. One later in the callback can come after
    the provider answered.
    A callback is a page load: ``CacheUnavailableMiddleware`` would show the
    player JSON.
    """

    @wraps(view)
    def unavailable(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        try:
            return view(request, *args, **kwargs)
        except CACHE_UNAVAILABLE as error:
            log_unavailable(error)
            return _back_to_the_web_app("unknown")

    return unavailable


def _callback_view(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view`` behind the limit, with an overtaken callback and a cache
    that does not answer both sent back to the web app,
    keeping its CSRF exemption, if any. Never in a transaction: it waits
    for the provider."""
    wrapped = _unavailable(_limited(_overtaken(view)))
    if getattr(view, "csrf_exempt", False):
        wrapped = csrf_exempt(wrapped)
    return wrapped


def _filter(
    patterns: "list[URLPattern | URLResolver]",
) -> "list[URLPattern | URLResolver]":
    kept: list[URLPattern | URLResolver] = []
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            inner = _filter(list(pattern.url_patterns))
            if not inner:
                continue
            route = str(pattern.pattern)
            make = path if isinstance(pattern.pattern, RoutePattern) else re_path
            kept.append(make(route, include(inner)))
        elif _kept(pattern.name):
            kept.append(
                URLPattern(
                    pattern.pattern,
                    _callback_view(pattern.callback),
                    pattern.default_args,
                    pattern.name,
                )
            )
    return kept


def provider_callback_urlpatterns() -> "list[URLPattern | URLResolver]":
    """The installed providers' callback URLs, each view limited and
    with an overtaken callback answered.

    Every other provider URL (each ``<id>_login`` page) is left out, so it
    answers 404, and ``allauth.urls`` itself is never mounted.
    """
    return _filter(build_provider_urlpatterns())
