"""The limits of an AI assistant's requests to the token endpoint (issue
#943, ADR 0159).

An assistant sends no secret, so anybody can send junk under its client id,
and every player of one assistant comes from a few addresses of its
provider. So the endpoint's limit per client IP
(``apps.partners.views.oauth_endpoint_throttle``) does not fit its players:

- A request that holds a live code or refresh token of the assistant it
  names (``live_assistant_bucket``) is counted by that assistant and that
  player together (``assistant_player_throttle``), never by IP address
  first. Its numbers are far below the assistant's own limit, so a few
  Accounts cannot use that up.
- Every other request is counted by IP address before anything else. Past
  that limit one kind still goes through: a used refresh token whose family
  has a live token (``ends_a_live_family``). The replay ends the family, so
  a full address never hides one.
- ``assistant_throttle`` is the assistant's own limit over all its players.
  ``apps.partners.oauth`` counts a request there only after every check, as
  the last step before the token is stored, and raises
  ``AssistantLimitReached`` past the limit, so the whole request rolls back
  and its code or refresh token still works later.
"""

import hashlib
from collections.abc import Mapping
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from oauth2_provider.models import get_grant_model, get_refresh_token_model

from apps.partners import assistant_connections
from config.throttling import DAY, MINUTE, FixedWindowThrottle, Windows


class AssistantPlayerThrottle(FixedWindowThrottle):
    """Per assistant and player."""

    def limits(self) -> Windows:
        return (
            ("minute", settings.OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY, DAY),
        )


class AssistantThrottle(FixedWindowThrottle):
    """Per assistant, over all its players."""

    def limits(self) -> Windows:
        return (
            ("minute", settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.OAUTH_ASSISTANT_THROTTLE_PER_DAY, DAY),
        )


assistant_player_throttle = AssistantPlayerThrottle("oauth_assistant_player")
assistant_throttle = AssistantThrottle("oauth_assistant")


class AssistantLimitReached(Exception):
    """An assistant is over its own limit. Not an OAuth error, so oauthlib
    lets it through and the request's transaction rolls back."""

    def __init__(self, wait: float | None) -> None:
        super().__init__("The assistant is over its limit.")
        self.wait = wait


# The parameter that holds the credential of each player grant.
_CREDENTIALS = {"authorization_code": "code", "refresh_token": "refresh_token"}


def _is_text(value: str | None) -> bool:
    """Whether ``value`` can be looked up: not empty, and text that Postgres
    takes (no NUL, and nothing UTF-8 cannot write)."""
    if not value or "\x00" in value:
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def names_a_credential(data: Mapping[str, str]) -> bool:
    """Whether ``data``, a token request's form, could be an assistant's: a
    player grant with its code or refresh token and a client id. Reads only
    the form. A NUL in any value makes it no."""
    credential = _CREDENTIALS.get(data.get("grant_type") or "")
    return (
        credential is not None
        and _is_text(data.get("client_id"))
        and _is_text(data.get(credential))
        and not any("\x00" in value for value in data.values())
    )


def live_assistant_bucket(data: Mapping[str, str]) -> str | None:
    """The bucket of the assistant and the player whose live code or refresh
    token ``data`` holds, or None. One query.

    Live as the endpoint itself reads it: issued to the AI assistant with
    that client id, and a code that has not expired (a used one is
    deleted), or a refresh token that is not revoked (a used one is),
    has not expired, and whose connection has not ended (#944).
    """
    if not names_a_credential(data):
        return None
    now = timezone.now()
    owner = {
        "application__client_id": data["client_id"],
        "application__is_assistant": True,
    }
    if data["grant_type"] == "authorization_code":
        rows = get_grant_model().objects.filter(
            code=data["code"], expires__gt=now, **owner
        )
    else:
        # A refresh token's days count from when its access token expires.
        lifetime = timedelta(days=settings.OAUTH_REFRESH_TOKEN_EXPIRE_DAYS)
        rows = get_refresh_token_model().objects.filter(
            assistant_connections.is_live(now, "token_family"),
            token_checksum=token_checksum(data["refresh_token"]),
            revoked__isnull=True,
            access_token__expires__gt=now - lifetime,
            **owner,
        )
    found = rows.values_list("application_id", "user_id").first()
    return None if found is None else f"{found[0]}:{found[1]}"


def ends_a_live_family(data: Mapping[str, str]) -> bool:
    """Whether ``data`` replays a used refresh token of the AI assistant it
    names, whose family still has a live refresh token. One query.

    The endpoint ends the family for it and issues nothing, so this is true
    once for each family. The caller checks that the request sends no secret:
    one that does is refused before the family ends.
    """
    if data.get("grant_type") != "refresh_token" or not names_a_credential(data):
        return False
    tokens = get_refresh_token_model().objects
    family = (
        tokens.filter(
            token_checksum=token_checksum(data["refresh_token"]),
            revoked__isnull=False,
            application__client_id=data["client_id"],
            application__is_assistant=True,
        )
        .values("token_family")
        .filter(token_family__isnull=False)
    )
    return bool(tokens.filter(token_family__in=family, revoked__isnull=True).exists())


def token_checksum(token: str) -> str:
    """How django-oauth-toolkit finds a token by its value."""
    return hashlib.sha256(token.encode()).hexdigest()
