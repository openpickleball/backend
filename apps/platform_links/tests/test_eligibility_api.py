"""The linked player's age and gender division, for a partner (issue #563).

``GET /api/v1/me/eligibility`` returns, for a Log in with OPEN token that
holds ``eligibility:read``, the player's OPEN Code, age, and gender
division, whatever the player's OPEN privacy settings, and for a player
aged 13 to 17 too (ADR 0132). Every other token is refused: one without
the scope (a link made before it existed), a client credentials token,
and one for a player OPEN does not share with partners. Made-up data
only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.partners import linked_apps
from apps.partners.approval import withdraw_linking
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import linking_application, reviewer
from apps.partners.tests.linking_flow import player_tokens, refresh
from apps.platform_links.models import LinkSource
from apps.platform_links.services import link_by_player_token
from apps.platform_links.tests.test_me_api import _headers, _me, _token
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

ELIGIBILITY = "/api/v1/me/eligibility"
SCOPE = "eligibility:read"
ALL = "eligibility:read profile:read ratings:read"
# 30 June 2026 at UTC-12 begins at 12:00 UTC.
BEFORE_JUNE_30 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
JUNE_30 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _now(monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, JUNE_30)


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player() -> Player:
    # 46 on the fixed date.
    return PlayerFactory.create(
        birth_year=1980, birth_month=3, gender_division="womens"
    )


def _eligibility(raw: str | None) -> Any:
    return Client().get(ELIGIBILITY, headers=_headers(raw))


def _body(player: Player, age: int, division: str | None) -> dict[str, Any]:
    return {
        "player": player.public_code,
        "age": age,
        "gender_division": division,
    }


# What it returns


def test_it_returns_only_the_code_age_and_division(
    application: PartnerApplication, player: Player
) -> None:
    response = _eligibility(_token(application, SCOPE, account=player.account))

    assert response.status_code == 200, response.content
    assert response.json() == _body(player, 46, "womens")
    assert "no-store" in response["Cache-Control"]


def test_it_ignores_the_players_privacy_settings(
    application: PartnerApplication, player: Player
) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes={
            "age_group_visibility": Visibility.PRIVATE,
            "gender_division_visibility": Visibility.PRIVATE,
        },
    )

    response = _eligibility(_token(application, SCOPE, account=player.account))

    assert response.json() == _body(player, 46, "womens")


def test_it_returns_the_age_of_a_player_aged_13_to_17(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(birth_year=2011, birth_month=3, gender_division="mens")

    response = _eligibility(_token(application, SCOPE, account=minor.account))

    assert response.status_code == 200, response.content
    assert response.json() == _body(minor, 15, "mens")


@pytest.mark.parametrize(
    ("birth_year", "before", "after"), [(2008, 17, 18), (1976, 49, 50)]
)
def test_the_age_changes_when_the_last_day_of_the_birth_month_begins(
    monkeypatch: pytest.MonkeyPatch,
    application: PartnerApplication,
    birth_year: int,
    before: int,
    after: int,
) -> None:
    player = PlayerFactory.create(birth_year=birth_year, birth_month=6)
    raw = _token(application, SCOPE, account=player.account)

    _at(monkeypatch, BEFORE_JUNE_30)
    assert _eligibility(raw).json()["age"] == before

    _at(monkeypatch, JUNE_30)
    assert _eligibility(raw).json()["age"] == after


def test_a_removed_division_is_null_and_the_age_still_answers(
    application: PartnerApplication, player: Player
) -> None:
    Player.objects.filter(pk=player.pk).update(gender_division="")

    response = _eligibility(_token(application, SCOPE, account=player.account))

    assert response.status_code == 200
    assert response.json() == _body(player, 46, None)


# Who is refused


@pytest.mark.parametrize(
    "scope", ["profile:read ratings:read", "profile:read", "ratings:read"]
)
def test_a_token_without_the_scope_is_403(
    application: PartnerApplication, player: Player, scope: str
) -> None:
    response = _eligibility(_token(application, scope, account=player.account))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert f'scope="{SCOPE}"' in response["WWW-Authenticate"]


def test_the_scope_does_not_open_the_other_player_operations(
    application: PartnerApplication, player: Player
) -> None:
    response = _me(_token(application, SCOPE, account=player.account))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_a_platform_link_alone_gives_nothing(
    application: PartnerApplication, player: Player
) -> None:
    # The player's own link proves who they are, not what they allowed.
    link, _created = link_by_player_token(
        application, player.account, "made-up-platform-5631"
    )
    assert link.source == LinkSource.OAUTH_LINKED

    old = _eligibility(_token(application, "profile:read", account=player.account))
    machine = _eligibility(_token(application, SCOPE))

    assert old.json()["code"] == "insufficient_scope"
    assert machine.json()["code"] == "player_token_required"


def test_a_client_credentials_token_is_403(application: PartnerApplication) -> None:
    # The submitter Scope Set holds the scope, and the token has no player.
    response = _eligibility(_token(application, SCOPE))

    assert response.status_code == 403
    assert response.json()["code"] == "player_token_required"


def test_a_read_only_client_credentials_token_is_403() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)

    response = _eligibility(_token(application, SCOPE))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_no_token_is_401() -> None:
    assert _eligibility(None).status_code == 401


def test_an_inactive_account_is_401(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, SCOPE, account=player.account)
    type(player.account).objects.filter(pk=player.account_id).update(is_active=False)

    assert _eligibility(raw).status_code == 401


def _unshared(case: str) -> Any:
    """An Account whose player OPEN does not share with partners."""
    if case == "no_player":
        return UserFactory.create()
    player = PlayerFactory.create()
    values: dict[str, dict[str, int | None]] = {
        "removed_birth": {"birth_year": None, "birth_month": None},
        "removed_year": {"birth_year": None},
        "removed_month": {"birth_month": None},
        # 12 until 30 June 2026 ends at UTC-12: a wrong stored value.
        "under_13": {"birth_year": 2013, "birth_month": 7},
    }
    Player.objects.filter(pk=player.pk).update(**values[case])
    return player.account


@pytest.mark.parametrize(
    "case",
    ["no_player", "removed_birth", "removed_year", "removed_month", "under_13"],
)
def test_every_unshared_player_gets_the_answer_of_get_me(
    application: PartnerApplication, case: str
) -> None:
    raw = _token(application, ALL, account=_unshared(case))

    response, me = _eligibility(raw), _me(raw)

    assert response.status_code == me.status_code == 403
    assert response.json() == me.json()
    assert response.json()["code"] == "player_token_required"
    varies = {"X-Request-ID", "Expires"}
    assert {k: v for k, v in response.headers.items() if k not in varies} == {
        k: v for k, v in me.headers.items() if k not in varies
    }


def test_a_player_is_shared_from_their_13th_birthday(
    monkeypatch: pytest.MonkeyPatch, application: PartnerApplication
) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(birth_year=2013, birth_month=6)
    raw = _token(application, SCOPE, account=player.account)

    _at(monkeypatch, BEFORE_JUNE_30)
    assert _eligibility(raw).status_code == 403

    _at(monkeypatch, JUNE_30)
    assert _eligibility(raw).json()["age"] == 13


# Links made before the scope, and links that ended


def test_a_refresh_of_an_old_token_never_gains_the_scope(
    application: PartnerApplication, player: Player
) -> None:
    old = player_tokens(application, player.account)

    refreshed = refresh(application, old["refresh_token"]).json()

    assert SCOPE not in refreshed["scope"].split()
    assert _eligibility(refreshed["access_token"]).status_code == 403


def test_a_link_with_the_scope_works_and_keeps_it_on_refresh(
    application: PartnerApplication, player: Player
) -> None:
    tokens = player_tokens(application, player.account, scope=ALL)
    assert _eligibility(tokens["access_token"]).status_code == 200

    refreshed = refresh(application, tokens["refresh_token"]).json()

    assert _eligibility(refreshed["access_token"]).json()["age"] == 46


def test_removing_the_app_ends_access_at_once(
    application: PartnerApplication, player: Player
) -> None:
    tokens = player_tokens(application, player.account, scope=ALL)
    assert _eligibility(tokens["access_token"]).status_code == 200

    linked_apps.revoke_linked_app(player.account, application.client_id)

    assert _eligibility(tokens["access_token"]).status_code == 401
    assert refresh(application, tokens["refresh_token"]).status_code == 400


def test_withdrawing_linking_ends_access_at_once(
    application: PartnerApplication, player: Player
) -> None:
    tokens = player_tokens(application, player.account, scope=ALL)
    assert _eligibility(tokens["access_token"]).status_code == 200

    withdraw_linking(application, actor=reviewer(), reason="Made-up review reason.")

    assert _eligibility(tokens["access_token"]).status_code == 401
    assert refresh(application, tokens["refresh_token"]).status_code == 400


def test_an_expired_token_is_401(
    monkeypatch: pytest.MonkeyPatch, application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, SCOPE, account=player.account)

    _at(monkeypatch, JUNE_30 + timedelta(hours=2))

    assert _eligibility(raw).status_code == 401


# What a read costs and records


def test_it_takes_the_queries_of_get_me_and_never_reads_a_name(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, ALL, account=player.account)
    _me(raw)
    with CaptureQueriesContext(connection) as me:
        assert _me(raw).status_code == 200
    with CaptureQueriesContext(connection) as eligibility:
        assert _eligibility(raw).status_code == 200

    assert len(eligibility) == len(me) == 2
    sql = " ".join(query["sql"] for query in eligibility.captured_queries)
    assert "gender_division" in sql
    assert "first_name" not in sql
    assert "gender_division" not in " ".join(
        query["sql"] for query in me.captured_queries
    )


def test_a_read_records_no_audit_event(
    application: PartnerApplication, player: Player
) -> None:
    raw = _token(application, SCOPE, account=player.account)
    before = AuditEvent.objects.count()

    assert _eligibility(raw).status_code == 200

    assert AuditEvent.objects.count() == before


def test_the_operation_declares_its_own_scope() -> None:
    from config.api import api

    operation = api.get_openapi_schema()["paths"][ELIGIBILITY]["get"]

    assert operation["operationId"] == "get_linked_player_eligibility"
    assert operation["security"] == [{"PartnerAuth": [Scope.ELIGIBILITY_READ.value]}]
