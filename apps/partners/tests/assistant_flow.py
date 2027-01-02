"""Helpers for an AI assistant's requests to the token and revoke
endpoints (issue #942): a client id and no secret. An assistant also names
OPEN's MCP server as its ``resource``, and its codes and tokens carry it
(#943). The browser steps are ``linking_flow``'s. Made-up data only.
"""

import base64
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
    set_token_value,
)

from apps.accounts.tests.factories import UserFactory
from apps.partners import assistant_connections
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.factories import LINKING_REDIRECT_URI
from apps.partners.tests.linking_flow import TOKEN_URL

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

REVOKE_URL = "/oauth/revoke_token/"
SCOPE = "players:read"

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()


def _own_resource(application: PartnerApplication) -> list[str]:
    """What the application's codes and tokens carry."""
    return [ASSISTANT_RESOURCE] if application.is_assistant else []


def _named_resource(
    application: PartnerApplication, extra: dict[str, Any]
) -> dict[str, Any]:
    """``extra``, with the resource an assistant names unless it gives one.
    A ``resource`` of None is left out."""
    named = {"resource": ASSISTANT_RESOURCE} if application.is_assistant else {}
    return {
        name: value
        for name, value in {**named, **extra}.items()
        if value is not None or name != "resource"
    }


def post(
    application: PartnerApplication,
    url: str = TOKEN_URL,
    *,
    authorization: str | None = None,
    **data: Any,
) -> Any:
    """A form with the client's id and no secret, unless ``data`` or
    ``authorization`` adds one."""
    headers = {} if authorization is None else {"Authorization": authorization}
    return Client().post(
        url, {"client_id": application.client_id, **data}, headers=headers
    )


def stored_code(
    application: PartnerApplication,
    scope: str = SCOPE,
    *,
    account: "_User | None" = None,
    method: str = "S256",
    resource: list[str] | None = None,
) -> tuple[str, str]:
    """A code as the consent step stores one, and its PKCE verifier."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    s256 = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    code = secrets.token_urlsafe(32)
    Grant.objects.create(
        application=application,
        user=account or UserFactory.create(),
        code=code,
        expires=timezone.now() + timedelta(seconds=60),
        redirect_uri=LINKING_REDIRECT_URI,
        scope=scope,
        code_challenge=s256 if method == "S256" else verifier if method else "",
        code_challenge_method=method,
        resource=_own_resource(application) if resource is None else resource,
    )
    return code, verifier


def exchange(
    application: PartnerApplication, code: str, verifier: str | None, **extra: Any
) -> Any:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": LINKING_REDIRECT_URI,
        **_named_resource(application, extra),
    }
    if verifier is not None:
        data["code_verifier"] = verifier
    return post(application, **data)


def refresh(application: PartnerApplication, token: str, **extra: Any) -> Any:
    data = _named_resource(application, extra)
    return post(application, grant_type="refresh_token", refresh_token=token, **data)


def stored_tokens(
    application: PartnerApplication,
    scope: str = SCOPE,
    account: "_User | None" = None,
    resource: list[str] | None = None,
    allowed_at: datetime | None = None,
) -> tuple[str, str]:
    """A player's live access and refresh token, stored as
    django-oauth-toolkit stores them, whatever the application may hold.
    An assistant's belong to a connection the player allowed at
    ``allowed_at``, now unless given (#944)."""
    owner = account or UserFactory.create()
    carried = _own_resource(application) if resource is None else resource
    access, raw = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=owner,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
        resource=carried,
    )
    set_token_value(token, access)
    token.save()
    family = uuid.uuid4()
    refresh_token = RefreshToken(
        application=application,
        user=owner,
        access_token=token,
        token_family=family,
        resource=carried,
    )
    set_token_value(refresh_token, raw)
    refresh_token.save()
    if application.is_assistant:
        assistant_connections.start(family, allowed_at or timezone.now())
    return access, raw


def live_tokens(application: PartnerApplication) -> int:
    """How many access and unrevoked refresh tokens it has."""
    return int(
        AccessToken.objects.filter(application=application).count()
        + RefreshToken.objects.filter(
            application=application, revoked__isnull=True
        ).count()
    )
