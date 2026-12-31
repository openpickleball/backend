"""The 503 when Valkey does not answer (#933, ADR 0030).

Sign-in, password reset, the OAuth endpoints, and the throttled API operations
count in the cache before they do anything else. When Valkey refuses the
connection or does not answer in time, they answer 503 with ``Retry-After``.
The request is refused, never let through without its limit.

Only redis-py's connection and timeout errors count (``CACHE_UNAVAILABLE``).
Its ``AuthenticationError`` is a connection error, so a wrong password in
``REDIS_URL`` answers 503 too: nobody can use the service, and the client did
nothing wrong. Any other error, such as a full Valkey's ``ResponseError``,
stays a 500.

``CacheUnavailableMiddleware`` answers for ``/api/v1/``, ``/oauth/``, and
``/_allauth/``, each in its own error format, and leaves every other path
alone. An error inside an API view reaches it too: the handler in
``config/api_errors.py`` raises it again. A social login callback
(``apps/accounts/social_urls.py``) catches the error itself. It is a page load,
so it goes back to the web app.

The text never says what failed (ADR 0112). The log line has the error's type
and no more, because its text names the host.
"""

import logging
from collections.abc import Callable
from typing import Final

from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

logger = logging.getLogger(__name__)

CACHE_UNAVAILABLE: Final = (RedisConnectionError, RedisTimeoutError)
UNAVAILABLE_STATUS: Final = 503
RETRY_AFTER_SECONDS: Final = 30
UNAVAILABLE_MESSAGE: Final = "The service is not available right now. Try again later."

_API_PREFIX: Final = "/api/v1/"
_OAUTH_PREFIX: Final = "/oauth/"
_ACCOUNTS_PREFIX: Final = "/_allauth/"


def log_unavailable(error: Exception) -> None:
    """The one log line of a request that the cache failed."""
    logger.warning("The cache did not answer: %s.", type(error).__name__)


def _answer(body: dict[str, object]) -> HttpResponse:
    response = JsonResponse(body, status=UNAVAILABLE_STATUS)
    response["Retry-After"] = str(RETRY_AFTER_SECONDS)
    response["Cache-Control"] = "no-store"
    return response


def _api_unavailable() -> HttpResponse:
    """The 503 as an ``ErrorResponse``."""
    return _answer(
        {"code": "unavailable", "message": UNAVAILABLE_MESSAGE, "errors": []}
    )


def _oauth_unavailable() -> HttpResponse:
    response = _api_unavailable()
    # The authorize view promises this on every answer, and an error skips
    # the code that sets it.
    response["Referrer-Policy"] = "no-referrer"
    return response


def _accounts_unavailable() -> HttpResponse:
    """The 503 in the error format of allauth's headless API."""
    return _answer(
        {
            "status": UNAVAILABLE_STATUS,
            "errors": [{"code": "unavailable", "message": UNAVAILABLE_MESSAGE}],
        }
    )


class CacheUnavailableMiddleware:
    """Answers 503 when a view raised because the cache did not answer."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        return self.get_response(request)

    def process_exception(
        self, request: HttpRequest, exception: Exception
    ) -> HttpResponseBase | None:
        if not isinstance(exception, CACHE_UNAVAILABLE):
            return None
        path = request.path_info
        if path.startswith(_API_PREFIX):
            answer = _api_unavailable
        elif path.startswith(_OAUTH_PREFIX):
            answer = _oauth_unavailable
        elif path.startswith(_ACCOUNTS_PREFIX):
            answer = _accounts_unavailable
        else:
            return None
        log_unavailable(exception)
        return answer()
