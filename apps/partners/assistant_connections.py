"""How long an AI assistant may act for a player (issue #944, ADR 0191).

A connection is one sign-in of one assistant by one player. It ends 90
days after the player allowed it, however often its tokens are refreshed.
django-oauth-toolkit keeps one ``token_family`` on every refresh token of a
sign-in, and ``AssistantConnection`` keeps when the player allowed that
family. This module is the one place for the rule. ``apps.partners.oauth``
starts a connection at the exchange, refuses a refresh once it ended, and
never lets an access token outlive it.

A family with no row has no connection, so its refresh token is refused. A
platform has no connections.
"""

from datetime import datetime, timedelta
from typing import Any, Final

from django.db.models import Exists, OuterRef, QuerySet
from django.utils import timezone

from apps.partners.models import AssistantConnection

# The owner's decision (ADR 0159), never a setting.
CONNECTION_LIFETIME: Final = timedelta(days=90)
# ``expires_in`` counts whole seconds, so less than one is nothing left.
_LEAST: Final = timedelta(seconds=1)


def ends_at(allowed_at: datetime) -> datetime:
    """When a connection the player allowed at ``allowed_at`` ends."""
    return allowed_at + CONNECTION_LIFETIME


def seconds_left(allowed_at: datetime) -> int:
    """The whole seconds until that connection ends, 0 or less once it
    did."""
    return int((ends_at(allowed_at) - timezone.now()).total_seconds())


def start(token_family: Any, allowed_at: datetime) -> None:
    """Store the connection of a new sign-in, in its transaction."""
    AssistantConnection.objects.create(token_family=token_family, allowed_at=allowed_at)


def _live(now: datetime) -> "QuerySet[AssistantConnection]":
    return AssistantConnection.objects.filter(
        allowed_at__gte=now - CONNECTION_LIFETIME + _LEAST
    )


def allowed_at(token_family: Any) -> datetime | None:
    """When the player allowed the live connection of ``token_family``.
    None when it ended, or when there is none."""
    allowed: datetime | None = (
        _live(timezone.now())
        .filter(token_family=token_family)
        .values_list("allowed_at", flat=True)
        .first()
    )
    return allowed


def is_live(now: datetime, family: str) -> Exists:
    """Whether the token family in the outer query's column ``family`` has a
    live connection."""
    return Exists(_live(now).filter(token_family=OuterRef(family)))


def delete_ended() -> None:
    """Delete every connection that ended (the daily token sweep)."""
    AssistantConnection.objects.filter(
        allowed_at__lte=timezone.now() - CONNECTION_LIFETIME
    ).delete()
