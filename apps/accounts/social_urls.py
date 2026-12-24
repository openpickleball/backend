"""The provider callback URLs OPEN serves for social login (#176, ADR 0151).

allauth's provider URLs come in pairs: ``<id>_login``, a page that starts
a login with a GET, and ``<id>_callback``, where the provider sends the
browser back. OPEN starts every login from the headless redirect form
(``auth/provider/redirect``), so only the callbacks are served, under
``/_allauth/accounts/`` (``config/urls.py``). The dummy provider, which
only the tests install, has no callback: its ``dummy_authenticate`` form
stands in for one.

Each callback runs in one transaction, so a connect's provider account
row and its ``social.connect`` Audit Event commit together. It locks a
signed-in session's Account first (``_account_first``). Before it
opens, the callback counts against ``provider_callback`` in
``ACCOUNT_RATE_LIMITS``, per client IP. A callback that another request of
the same browser overtook goes back to the web app too (``_overtaken``).
"""

from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any

from allauth.core.internal import ratelimit
from allauth.core.internal.httpkit import add_query_params
from allauth.urls import build_provider_urlpatterns
from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.db import transaction
from django.http import HttpResponseRedirect
from django.urls import URLPattern, URLResolver, include, path, re_path
from django.urls.resolvers import RoutePattern
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.social_adapter import lock_account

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
    or deleted this one's session row before allauth saved it (#177).

    A reload during the token exchange sends the callback twice. The first
    login gives the session a new key, so the second cannot save the old
    one (``UpdateError``). ``view`` must be the whole transaction, so that
    it has rolled back by the time this catches the error.

    A row deleted after that save, such as by a sign-out in another tab
    during the exchange, is not caught here: the callback commits, and
    Django's session middleware can then answer 400. A connect that
    committed stands.
    """

    @wraps(view)
    def overtaken(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        session_key = request.session.session_key
        try:
            return view(request, *args, **kwargs)
        except UpdateError:
            # Django's session middleware runs next. It would save a changed
            # session again (a 400), and delete the cookie of an empty one,
            # which may already be the winning sign-in's. A store that has
            # its key and was never read does neither: do not read it here.
            request.session = type(request.session)(session_key)
            return _back_to_the_web_app("unknown")

    return overtaken


def _limited(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view`` behind the ``provider_callback`` limit (#177).

    Over the limit, the browser goes to the web app's provider page with
    ``error=rate_limited``: nothing is sent to the provider, nobody is
    signed in, and the login's state stays unused. The limit is here, not
    on the redirect form, because concurrent callbacks can share one state.
    """

    @wraps(view)
    def limited(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        # allauth's public consume() never counts a GET, and a callback is
        # one, so this calls the function under it with limit_get.
        if not ratelimit.consume(
            request, app="allauth.account", action="provider_callback", limit_get=True
        ):
            return _back_to_the_web_app("rate_limited")
        return view(request, *args, **kwargs)

    return limited


def _account_first(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view`` with the signed-in Account's row locked first (#177).

    allauth saves the session (the login's state is used) before it asks
    the provider for a token, so that row stays locked meanwhile. A
    password change on another device locks the Account, then deletes this
    session's row: without the Account's lock first, the two could wait on
    each other. Call inside the callback's transaction. ``pre_social_login``
    still locks and checks the Account for a connect.
    """

    @wraps(view)
    def account_first(request: "HttpRequest", *args: Any, **kwargs: Any) -> Any:
        if request.user.is_authenticated:
            lock_account(request.user.pk)
        return view(request, *args, **kwargs)

    return account_first


def _callback_view(view: Callable[..., Any]) -> Callable[..., Any]:
    """``view`` in one transaction, with the limit checked before it opens
    and an overtaken callback answered after it rolls back, keeping its CSRF
    exemption, if any. The Account's lock is the transaction's first."""
    wrapped = _limited(_overtaken(transaction.atomic(_account_first(view))))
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
    """The installed providers' callback URLs, each view limited and in a
    transaction.

    Every other provider URL (each ``<id>_login`` page) is left out, so it
    answers 404, and ``allauth.urls`` itself is never mounted.
    """
    return _filter(build_provider_urlpatterns())
