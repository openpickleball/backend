"""Which of an Account's Log in with OPEN tokens are live (issue #77).

One rule, shared by the linked apps list and removal
(``apps.partners.linked_apps``) and the player's own platform link
(``apps.platform_links.services.link_by_player_token``): an access token
the Account holds from a Partner Application is live while it has not
expired, or while its refresh token is not revoked and the refresh
lifetime (``OAUTH_REFRESH_TOKEN_EXPIRE_DAYS`` after the access token's
expiry) has not passed. An AI assistant's refresh token is live only while
its connection is (#944, ADR 0191). django-oauth-toolkit refuses a refresh token
whose access token is gone, so such a token is not live. Client
credentials tokens have no Account and are never a player's.
"""

from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.partners import assistant_connections


def live_player_tokens(account_id: Any, now: datetime) -> "models.QuerySet[Any]":
    """The Account's live player tokens, as access token rows."""
    return all_live_player_tokens(now).filter(user_id=account_id)


def all_live_player_tokens(now: datetime) -> "models.QuerySet[Any]":
    """Every Account's live player tokens, as access token rows."""
    refreshable = Q(refresh_token__isnull=False, refresh_token__revoked__isnull=True)
    days = settings.OAUTH_REFRESH_TOKEN_EXPIRE_DAYS
    if days:
        refreshable &= Q(expires__gt=now - timedelta(days=days))
    refreshable &= Q(application__is_assistant=False) | Q(
        assistant_connections.is_live(now, "refresh_token__token_family")
    )
    tokens: models.QuerySet[Any] = (
        get_access_token_model()
        .objects.filter(user_id__isnull=False, application_id__isnull=False)
        .filter(Q(expires__gt=now) | refreshable)
    )
    return tokens


def holds_live_player_token(account_id: Any, application_id: Any) -> bool:
    """Whether the Account holds a live player token from the application."""
    return (
        live_player_tokens(account_id, timezone.now())
        .filter(application_id=application_id)
        .exists()
    )
