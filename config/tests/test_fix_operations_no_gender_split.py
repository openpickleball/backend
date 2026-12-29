"""The Ratings tab told all staff how many provisional ratings are in men's,
women's, and mixed doubles, which splits players by gender division (#818,
ADR 0165, OD6). Made-up data only."""

import re

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import OFFICIAL_RATING_FORMATS, RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_state
from config import operations

pytestmark = pytest.mark.django_db

CATEGORIES = tuple(
    value for value in RatingFormat.values if value not in OFFICIAL_RATING_FORMATS
)


@pytest.fixture(autouse=True)
def _no_broker_or_kept_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)
    cache.clear()


def _provisional(client: Client) -> set[str]:
    """What the row says, each count on its own."""
    client.force_login(UserFactory.create(is_staff=True))
    html = client.get(
        reverse("admin:operations_tab", args=["ratings"])
    ).content.decode()
    row = re.search(
        r'<th scope="row">Provisional ratings</th><td>(.*?)</td>', html, re.DOTALL
    )
    assert row
    return set(row[1].split(", "))


def test_od6_provisional_ratings_are_not_split_by_gender_division(
    client: Client,
) -> None:
    make_state(PlayerFactory.create(), rating_format=RatingFormat.SINGLES)
    for category in CATEGORIES:
        player = PlayerFactory.create()
        make_state(player, rating_format=RatingFormat.DOUBLES)
        make_state(player, rating_format=category)

    assert _provisional(client) == {"Singles 1", f"Doubles {len(CATEGORIES)}"}


@pytest.mark.parametrize("category", CATEGORIES)
def test_od6_a_provisional_rating_in_a_category_is_not_shown(
    client: Client, category: str
) -> None:
    make_state(PlayerFactory.create(), rating_format=category)

    assert _provisional(client) == {"none"}
