"""The linked player's identity and the platform's own ID for them (#75).

``GET /api/v1/me`` returns, for a Log in with OPEN token holding
``profile:read``, the player's OPEN Code and public profile URL and
nothing else. ``PUT /api/v1/me/platform-link`` lets the platform send its
own player ID for that player, server to server, with the token (owner's
decision on #75, point 2). A client credentials token has no player and
gets 403 ``player_token_required``. Made-up data only.
"""

import base64
import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    consent_handle,
    pkce,
    query,
    signed_in,
)
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

ME = "/api/v1/me"
PLATFORM_LINK = "/api/v1/me/platform-link"
PLATFORM_ID = "made-up-platform-5531"
OTHER_ID = "made-up-platform-5532"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The partner throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player() -> Player:
    player: Player = PlayerFactory.create()
    return player


def _token(
    application: PartnerApplication,
    scope: str = "profile:read ratings:read",
    *,
    account: Any = None,
) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=account,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _headers(raw: str | None) -> dict[str, str]:
    return {} if raw is None else {"Authorization": f"Bearer {raw}"}


def _me(raw: str | None) -> Any:
    return Client().get(ME, headers=_headers(raw))


def _put(raw: str | None, platform_player_id: Any = PLATFORM_ID) -> Any:
    return Client().put(
        PLATFORM_LINK,
        {"platform_player_id": platform_player_id},
        content_type="application/json",
        headers=_headers(raw),
    )


def _profile_url(player: Player) -> str:
    return f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}"


# --- GET /api/v1/me ---


def test_me_returns_only_the_players_code_and_profile_url(
    application: PartnerApplication, player: Player
) -> None:
    response = _me(_token(application, account=player.account))

    assert response.status_code == 200, response.content
    assert response.json() == {
        "player": player.public_code,
        "profile_url": _profile_url(player),
    }


def test_me_for_a_player_aged_13_to_17_answers_like_an_adult(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(minor=True)

    response = _me(_token(application, account=minor.account))

    assert response.status_code == 200, response.content
    assert response.json() == {
        "player": minor.public_code,
        "profile_url": _profile_url(minor),
    }


def test_me_works_with_profile_read_alone(
    application: PartnerApplication, player: Player
) -> None:
    response = _me(_token(application, "profile:read", account=player.account))

    assert response.status_code == 200


def test_me_without_profile_read_is_403(
    application: PartnerApplication, player: Player
) -> None:
    response = _me(_token(application, "ratings:read", account=player.account))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert 'scope="profile:read"' in response["WWW-Authenticate"]


def test_me_without_a_token_is_401() -> None:
    response = _me(None)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_me_with_a_client_credentials_token_is_403(
    application: PartnerApplication,
) -> None:
    # The submitter Scope Set holds profile:read, so the token passes the
    # scope check and is refused for having no player.
    response = _me(_token(application, "profile:read"))

    assert response.status_code == 403
    assert response.json()["code"] == "player_token_required"


def test_me_with_a_read_only_client_credentials_token_is_403() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)

    response = _me(_token(application, "profile:read ratings:read"))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_me_for_an_inactive_account_is_401(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, account=player.account)
    type(player.account).objects.filter(pk=player.account_id).update(is_active=False)

    assert _me(raw).status_code == 401


@pytest.mark.parametrize("case", ["no_player", "removed_birth", "minor_removed_birth"])
def test_me_for_a_player_not_shared_with_partners_is_403(
    application: PartnerApplication, case: str
) -> None:
    if case == "no_player":
        account = UserFactory.create()
    else:
        found = PlayerFactory.create(minor=case == "minor_removed_birth")
        Player.objects.filter(pk=found.pk).update(birth_year=None, birth_month=None)
        account = found.account

    response = _me(_token(application, account=account))

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "player_token_required"
    assert "18" not in body["message"]


def test_me_after_linking_is_withdrawn_is_403(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, account=player.account)
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_approved_at=None, linking_approved_by=None
    )

    assert _me(raw).status_code == 403


# --- PUT /api/v1/me/platform-link ---


def test_put_links_the_platform_id_to_the_player(
    application: PartnerApplication, player: Player
) -> None:
    response = _put(_token(application, account=player.account))

    assert response.status_code == 201, response.content
    assert response.json() == {
        "player": player.public_code,
        "platform_player_id": PLATFORM_ID,
    }
    link = PlatformPlayerLink.objects.get()
    assert link.source == LinkSource.OAUTH_LINKED
    assert link.player == player
    assert link.application == application
    assert link.confirmed_at is not None
    (event,) = AuditEvent.objects.filter(action=AuditAction.PLATFORM_PLAYER_LINK_CREATE)
    assert event.actor_application_id == application.pk
    assert PLATFORM_ID not in str([event.before, event.after])


def test_put_links_a_player_aged_13_to_17_like_an_adult(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(minor=True)

    response = _put(_token(application, account=minor.account))

    assert response.status_code == 201, response.content
    assert response.json() == {
        "player": minor.public_code,
        "platform_player_id": PLATFORM_ID,
    }
    assert PlatformPlayerLink.objects.get().player == minor


def test_put_the_same_link_again_is_200_unchanged(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, account=player.account)
    assert _put(raw).status_code == 201

    again = _put(raw)

    assert again.status_code == 200
    assert again.json()["platform_player_id"] == PLATFORM_ID
    assert PlatformPlayerLink.objects.count() == 1


def test_put_a_changed_id_for_the_same_player_is_409(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, account=player.account)
    assert _put(raw).status_code == 201

    response = _put(raw, OTHER_ID)

    assert response.status_code == 409
    assert response.json()["code"] == "platform_link_taken"
    assert OTHER_ID not in response.content.decode()
    assert list(
        PlatformPlayerLink.objects.values_list("platform_player_id", flat=True)
    ) == [PLATFORM_ID]


def test_put_an_id_linked_to_another_player_is_409(
    application: PartnerApplication, player: Player
) -> None:
    other = PlayerFactory.create()
    assert _put(_token(application, account=other.account)).status_code == 201

    response = _put(_token(application, account=player.account))

    assert response.status_code == 409
    assert response.json()["code"] == "platform_link_taken"
    assert PLATFORM_ID not in response.content.decode()
    assert PlatformPlayerLink.objects.get().player == other


def test_put_with_a_client_credentials_token_is_403(
    application: PartnerApplication,
) -> None:
    response = _put(_token(application, "profile:read"))

    assert response.status_code == 403
    assert response.json()["code"] == "player_token_required"
    assert not PlatformPlayerLink.objects.exists()


def test_put_without_profile_read_is_403(
    application: PartnerApplication, player: Player
) -> None:
    response = _put(_token(application, "ratings:read", account=player.account))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert not PlatformPlayerLink.objects.exists()


def test_put_without_a_token_is_401() -> None:
    assert _put(None).status_code == 401
    assert not PlatformPlayerLink.objects.exists()


@pytest.mark.parametrize("case", ["no_player", "removed_birth", "minor_removed_birth"])
def test_put_for_a_player_not_shared_with_partners_is_403(
    application: PartnerApplication, case: str
) -> None:
    if case == "no_player":
        account = UserFactory.create()
    else:
        found = PlayerFactory.create(minor=case == "minor_removed_birth")
        Player.objects.filter(pk=found.pk).update(birth_year=None, birth_month=None)
        account = found.account

    response = _put(_token(application, account=account))

    assert response.status_code == 403
    assert response.json()["code"] == "player_token_required"
    assert not PlatformPlayerLink.objects.exists()


@pytest.mark.parametrize("value", ["", "x" * 129, "made-up\x00id", 12])
def test_put_refuses_a_malformed_id(
    application: PartnerApplication, player: Player, value: Any
) -> None:
    response = _put(_token(application, account=player.account), value)

    assert response.status_code == 422
    assert not PlatformPlayerLink.objects.exists()


# --- end to end ---


def _basic(client_id: str) -> str:
    pair = f"{client_id}:{LINKING_SECRET}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def test_the_whole_flow_links_the_platform_id(application: PartnerApplication) -> None:
    player = PlayerFactory.create()
    browser = signed_in(player.account)
    verifier, challenge = pkce()
    handle = consent_handle(browser.get(authorize_url(application, challenge)))
    approved = approve(browser, handle)
    assert approved.status_code == 200, approved.content
    code = query(approved.json()["redirect_to"])["code"][0]
    issued = Client().post(
        "/oauth/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
        },
        headers={"Authorization": _basic(application.client_id)},
    )
    assert issued.status_code == 200, issued.content
    raw = issued.json()["access_token"]

    me = _me(raw)
    linked = _put(raw)

    assert me.status_code == 200
    assert me.json() == {
        "player": player.public_code,
        "profile_url": _profile_url(player),
    }
    assert linked.status_code == 201
    assert PlatformPlayerLink.objects.get().player == player


def test_each_players_token_answers_about_that_player_only(
    application: PartnerApplication,
) -> None:
    players = [
        PlayerFactory.create(birth_year=1980, gender_division="mens"),
        PlayerFactory.create(birth_year=1990, gender_division="womens"),
    ]
    scope = "profile:read eligibility:read"
    tokens = [_token(application, scope, account=p.account) for p in players]

    for player, token in zip(players, tokens, strict=True):
        linked = _me(token)
        eligibility = Client().get(
            f"{ME}/eligibility", headers={"Authorization": f"Bearer {token}"}
        )
        assert linked.status_code == eligibility.status_code == 200
        assert linked.json()["player"] == player.public_code
        assert eligibility.json()["player"] == player.public_code
        assert eligibility.json()["gender_division"] == player.gender_division
