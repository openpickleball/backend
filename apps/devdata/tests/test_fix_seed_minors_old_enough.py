"""The seeded minors were 13 or older on every day a match may be dated (#727).

``PlayerFactory(minor=True)`` may make a player who is 13 today and was 12
for most of the past year, while the full level dates matches up to a year
back.
"""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.devdata import insights
from apps.devdata.management.commands.seed_dev_data import DEV_LOGINS, DEV_PASSWORD
from apps.matches.models import Match
from apps.players.age import MINIMUM_AGE, age_on, is_minor
from apps.players.models import Player
from apps.players.tests import factories

pytestmark = pytest.mark.match_age_limit


@pytest.mark.django_db
def test_full_minors_are_old_enough_a_year_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The factory's youngest minor: born in December of the latest year
    # it draws, so 13 today in December.
    monkeypatch.setattr(
        factories._faker,
        "random_int",
        # Faker names the bounds min and max.
        lambda min=0, max=9999, step=1: max,
    )
    preset = insights.PRESETS[insights.Level.FULL]
    builder = insights._Builder(preset, DEV_PASSWORD, DEV_LOGINS)
    earliest = timezone.localdate() - timedelta(days=preset.days)

    _, minors, _, _ = builder.players()

    assert minors
    for minor in minors:
        assert minor.birth_year is not None
        assert minor.birth_month is not None
        assert is_minor(minor.birth_year, minor.birth_month)
        assert age_on(minor.birth_year, minor.birth_month, earliest) >= MINIMUM_AGE


@pytest.mark.django_db
def test_sparse_minors_are_old_enough_on_each_match(settings: Settings) -> None:
    settings.DEBUG = True
    call_command("seed_dev_data", "--insights", "sparse", "--seed", "1")

    minors = [
        player
        for player in Player.objects.filter(birth_year__isnull=False)
        if is_minor(player.birth_year, player.birth_month)
    ]
    assert minors
    for minor in minors:
        played = Match.objects.filter(participants__player=minor)
        assert played.exists()
        for on in played.values_list("played_on", flat=True):
            assert age_on(minor.birth_year, minor.birth_month, on) >= MINIMUM_AGE
