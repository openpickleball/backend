"""Record the partner API's 409 and 429 answers in a sandbox (#74).

Settings add this middleware, last, only when ``OPEN_SANDBOX`` is on, so
production never runs it. It acts only on ``/api/v1/partner/`` answers to
a request that ``PartnerAuth`` accepted (``request.auth`` is the access
token), and writes only counts, flags, and times per ``client_id``
(``apps.sandbox.activity``), never a token, or anything from the request
or a player. When the cache does not answer, it records nothing and keeps
the answer: a sandbox whose Valkey is down gives production's 503 (#933).
"""

import json
import logging
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from oauth2_provider.models import get_access_token_model

from apps.sandbox import activity
from config.unavailable import CACHE_UNAVAILABLE

logger = logging.getLogger(__name__)

PARTNER_PREFIX = "/api/v1/partner/"
DUPLICATE_MATCH = "duplicate_match"


def _client_id(request: HttpRequest) -> str | None:
    token = getattr(request, "auth", None)
    if not isinstance(token, get_access_token_model()):
        return None
    application = token.application
    return None if application is None else str(application.client_id)


def _token_times(request: HttpRequest) -> activity.TokenTimes | None:
    """The times of the client credentials token ``_client_id`` found, or
    None for a player's token."""
    token = request.auth  # type: ignore[attr-defined]
    if token.user_id is not None:
        return None
    return activity.TokenTimes(created=token.created, expires=token.expires)


def _is_duplicate(response: HttpResponse) -> bool:
    try:
        body = json.loads(response.content)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(body, dict) and body.get("code") == DUPLICATE_MATCH


def _retry_after(response: HttpResponse) -> int | None:
    try:
        return int(response.headers.get("Retry-After", ""))
    except ValueError:
        return None


class SandboxActivityMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if not request.path.startswith(PARTNER_PREFIX):
            return response
        client_id = _client_id(request)
        if client_id is None:
            return response
        try:
            activity.record_request(
                client_id,
                status=response.status_code,
                duplicate=response.status_code == 409 and _is_duplicate(response),
                retry_after_seconds=(
                    _retry_after(response) if response.status_code == 429 else None
                ),
                token=_token_times(request),
            )
        except CACHE_UNAVAILABLE as error:
            # The type only: the text names the host.
            logger.warning("Sandbox activity not recorded: %s.", type(error).__name__)
        return response
