"""A request ID on every request (#66, ADR 0076).

``RequestIdMiddleware`` comes first in ``MIDDLEWARE``. It makes a new
UUID4 for each request (never one the client sends), puts it in
``config.logging.request_id`` while the request is handled, so every
record logged meanwhile carries it, and returns it in the
``X-Request-ID`` response header. The context is reset after the
response.

Django logs a 4xx or 5xx response that no exception produced only after
the middleware chain returns, when the request ID is already reset. So
this middleware logs it first, with Django's own ``log_response``, which
marks the response as logged and Django then skips it. The logged path
never holds a Log in with OPEN consent handle (#75) or a rating card's
token (#717).
"""

from collections.abc import Callable
from uuid import uuid4

from django.http import HttpRequest, HttpResponseBase
from django.utils.log import log_response

from config.logging import request_id
from config.sentry import without_path_tokens

HEADER = "X-Request-ID"


class RequestIdMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        value = uuid4().hex
        token = request_id.set(value)
        try:
            response = self.get_response(request)
            if response.status_code >= 400:
                # django-stubs types the response narrower than Django
                # reads it (status_code and the logged marker only).
                log_response(
                    "%s: %s",
                    response.reason_phrase,
                    without_path_tokens(request.path),
                    response=response,  # type: ignore[arg-type]
                    request=request,
                )
            response[HEADER] = value
            return response
        finally:
            request_id.reset(token)
