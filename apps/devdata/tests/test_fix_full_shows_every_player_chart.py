"""The full level opens the rating spread and the state chart (#727, ADR 0153).

Every seeded match was a coin flip, so every rating stayed near the
engine's default: two 0.5 bands, and a rating spread needs three groups
(CS16). The state chart had four states of players, and CS15 hides one
more beside the empty states, so it had no state to spare.

``apps.insights.disclosure`` holds the record's rules, so the spread is
published by it here. The state chart is counted here, with more headroom
than the rules ask for.
"""

from collections import Counter

import pytest
from django.core.management import call_command
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.insights.disclosure import PublishedChart, rating_spread
from apps.matches.models import MatchFormat
from apps.players.age import ADULT_AGE, age_on
from apps.players.models import Visibility
from apps.ratings.percentiles import percentile_population
from apps.ratings.shown import shown_rating

pytestmark = pytest.mark.match_age_limit

# Headroom over CS16's three groups.
WANTED_BANDS = 4
# CS12: a detail group that needs 20 players appears at 25. Headroom.
STATE_HEADROOM = 30
# CS15 hides one state beside the empty ones; four must stay.
WANTED_STATES = 5


@pytest.mark.django_db
def test_full_opens_the_rating_spread_and_the_state_chart(settings: Settings) -> None:
    settings.DEBUG = True
    call_command("seed_dev_data", "--insights", "full", "--seed", "1")

    for rating_format in (MatchFormat.SINGLES, MatchFormat.DOUBLES):
        # A shown rating is never outside 2.0 to 8.0, and a small band merges.
        ratings = percentile_population(rating_format).values_list(
            "rating", "params_version"
        )
        chart = rating_spread(
            [shown_rating(rating, params) for rating, params in ratings],
            rating_format=rating_format,
            version=None,
        ).chart
        assert isinstance(chart, PublishedChart), rating_format
        assert len(chart.groups) >= WANTED_BANDS, chart

    # CS3: the state chart counts adults on the release day.
    today = timezone.localdate()
    shown = Visibility.SIGNED_IN
    states = Counter(
        state.player.region
        for state in percentile_population(MatchFormat.DOUBLES).select_related(
            "player__privacy"
        )
        if state.player.privacy.city_region_visibility == shown
        and state.player.privacy.area_ranking_visibility == shown
        and age_on(state.player.birth_year, state.player.birth_month, today)
        >= ADULT_AGE
    )
    large = [state for state, size in states.items() if size >= STATE_HEADROOM]
    assert len(large) >= WANTED_STATES, states
