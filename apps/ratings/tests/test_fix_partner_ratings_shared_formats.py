"""Partner rating reads show only singles and doubles (#83).

A doubles category rating (mixed, men's, or women's doubles) names the
player's gender division, which no rating read gives a partner. Player
search limits other viewers to ``SHARED_KEYS`` for the same reason. The
batch lookup, by code and by platform player ID, one player's ratings,
and their rating history must leave every category out, with a history
``count`` that counts only what is shown. Made-up data only.
"""

import secrets
from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches.models import RatingFormat
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_history, make_state

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
SHOWN = {"singles", "doubles"}
CATEGORIES = (
    RatingFormat.MIXED_DOUBLES,
    RatingFormat.DOUBLES_MEN,
    RatingFormat.DOUBLES_WOMEN,
)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def setting() -> tuple[str, str, str]:
    """A read-only token, its Organizer's code, and a linked adult player
    with a rating and a history row in every format."""
    organizer = verified_organizer()
    application = approved_application(ScopeSet.READ_ONLY)
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    player = PlayerFactory.create()
    for rating_format in RatingFormat:
        make_state(player, rating_format=rating_format)
        make_history(player, rating_format=rating_format)
    links.create_link(
        member,
        organizer.pk,
        client_id=application.client_id,
        platform_player_id="made-up-platform-f1",
        player_code=player.public_code,
    )
    links.confirm_link(
        member,
        organizer.pk,
        client_id=application.client_id,
        player_code=player.public_code,
        platform_player_id="made-up-platform-f1",
    )
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope=Scope.RATINGS_READ,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw, organizer.public_code, player.public_code


def _get(raw: str, path: str, **params: str) -> dict:  # type: ignore[type-arg]
    response = Client().get(path, params, headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200
    body: dict = response.json()  # type: ignore[type-arg]
    return body


def test_the_batch_by_code_shows_only_singles_and_doubles(
    setting: tuple[str, str, str],
) -> None:
    raw, _, code = setting

    body = _get(raw, "/api/v1/partner/ratings", player=code)

    assert set(body["results"][0]["ratings"]) == SHOWN


def test_the_batch_by_platform_id_shows_only_singles_and_doubles(
    setting: tuple[str, str, str],
) -> None:
    raw, organizer, _ = setting

    body = _get(
        raw,
        "/api/v1/partner/ratings",
        platform_player_id="made-up-platform-f1",
        organizer=organizer,
    )

    assert set(body["results"][0]["ratings"]) == SHOWN


def test_one_players_ratings_show_only_singles_and_doubles(
    setting: tuple[str, str, str],
) -> None:
    raw, _, code = setting

    body = _get(raw, f"/api/v1/partner/players/{code}/ratings")

    assert set(body["ratings"]) == SHOWN


def test_one_players_history_shows_only_singles_and_doubles(
    setting: tuple[str, str, str],
) -> None:
    raw, _, code = setting

    body = _get(raw, f"/api/v1/partner/players/{code}/rating-history", limit="100")

    assert {item["rating_format"] for item in body["items"]} == SHOWN
    assert body["count"] == len(SHOWN)


def test_no_category_name_reaches_a_partner(setting: tuple[str, str, str]) -> None:
    raw, organizer, code = setting
    client = Client()
    headers = {"Authorization": f"Bearer {raw}"}

    texts = [
        client.get(
            "/api/v1/partner/ratings",
            {
                "player": code,
                "platform_player_id": "made-up-platform-f1",
                "organizer": organizer,
            },
            headers=headers,
        ).content,
        client.get(f"/api/v1/partner/players/{code}/ratings", headers=headers).content,
        client.get(
            f"/api/v1/partner/players/{code}/rating-history", headers=headers
        ).content,
    ]

    for text in texts:
        for category in CATEGORIES:
            assert str(category).encode() not in text
