"""Helpers for the MCP server's token exchange (issue #945): a player's
token from an approved AI assistant, the server's secret, and a request to
the endpoint. Made-up data only.
"""

import base64
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlencode

from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_refresh_token_model,
    set_token_value,
)

from apps.partners.models import PartnerApplication
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.factories import assistant_application
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()

EXCHANGE_URL: Final = "/oauth/exchange/"
EXCHANGE_GRANT: Final = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE: Final = "urn:ietf:params:oauth:token-type:access_token"


def player_account(**kwargs: Any) -> "_User":
    """An active Account with a Player that OPEN shares with partners."""
    account: _User = PlayerFactory.create(**kwargs).account
    return account


def player_token(
    application: PartnerApplication | None = None,
    account: "_User | None" = None,
    *,
    scope: str = "players:read",
    resource: list[str] | None = None,
    expires_in: timedelta = timedelta(hours=1),
    with_refresh: bool = False,
) -> tuple[str, Any]:
    """A raw player's token for the MCP server, and its stored row."""
    application = application or assistant_application()
    account = account or player_account()
    carried = [ASSISTANT_RESOURCE] if resource is None else resource
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=account,
        scope=scope,
        resource=carried,
        expires=timezone.now() + expires_in,
    )
    set_token_value(token, raw)
    token.save()
    if with_refresh:
        refresh_token = RefreshToken(
            application=application,
            user=account,
            access_token=token,
            resource=carried,
        )
        set_token_value(refresh_token, secrets.token_urlsafe(32))
        refresh_token.save()
    return raw, token


def basic(secret: str, client_id: str = "open-mcp") -> str:
    pair = f"{client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def form(raw: str, **changes: str) -> dict[str, str]:
    return {
        "grant_type": EXCHANGE_GRANT,
        "subject_token": raw,
        "subject_token_type": ACCESS_TOKEN_TYPE,
        **changes,
    }


def send(
    body: "str | bytes",
    secret: str | None,
    *,
    content_type: str = "application/x-www-form-urlencoded",
    path: str = EXCHANGE_URL,
    **headers: str,
) -> Any:
    if secret is not None:
        headers["Authorization"] = basic(secret)
    return Client().generic(
        "POST", path, body, content_type=content_type, headers=headers
    )


def exchange(raw: str, secret: str | None, **changes: str) -> Any:
    return send(urlencode(form(raw, **changes)), secret)
