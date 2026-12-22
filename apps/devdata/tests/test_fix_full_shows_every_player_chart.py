"""The full level opens the rating spread and the state chart (#727, ADR 0153).

Every seeded match was a coin flip, so every rating stayed near the
engine's default: two 0.5 bands, and a rating spread needs three groups
(CS16). The state chart had four states of players, and CS15 hides one
more beside the empty states, so it had no state to spare.

No code constant holds ADR 0153's numbers yet, so they are read from the
record here.
"""

from collections import Counter

import pytest
from django.core.management import call_command
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.matches.models import MatchFormat
from apps.players.age import ADULT_AGE, age_on
from apps.players.models import Visibility
from apps.ratings.percentiles import percentile_population

pytestmark = pytest.mark.match_age_limit

# CS9: 0.5 wide, from 2.0 to 8.0; the last band also holds 8.0.
BAND_LOW = 2.0
BAND_HIGH = 8.0
BAND_WIDTH = 0.5
# CS10: a rating band shows with 10 players.
RATING_BAND_MINIMUM = 10
# Headroom over CS16's three groups.
WANTED_BANDS = 4
# CS12: a detail group that needs 20 players appears at 25. Headroom.
STATE_HEADROOM = 30
# CS15 hides one state beside the empty ones; four must stay.
WANTED_STATES = 5


def _band(rating: float) -> int:
    last = int((BAND_HIGH - BAND_LOW) / BAND_WIDTH) - 1
    return min(int((rating - BAND_LOW) // BAND_WIDTH), last)


def _merged(ratings: list[float]) -> list[int]:
    """The group sizes after CS14: from the lowest band, a band under the
    minimum joins the next one up until the group is large enough; a last
    group still too small joins the one below."""
    counts = Counter(_band(rating) for rating in ratings)
    bands = int((BAND_HIGH - BAND_LOW) / BAND_WIDTH)
    groups: list[int] = []
    running = 0
    for band in range(bands):
        running += counts[band]
        if running >= RATING_BAND_MINIMUM:
            groups.append(running)
            running = 0
    if running and groups:
        groups[-1] += running
    return groups


@pytest.mark.django_db
def test_full_opens_the_rating_spread_and_the_state_chart(settings: Settings) -> None:
    settings.DEBUG = True
    call_command("seed_dev_data", "--insights", "full", "--seed", "1")

    for rating_format in (MatchFormat.SINGLES, MatchFormat.DOUBLES):
        ratings = list(
            percentile_population(rating_format).values_list("rating", flat=True)
        )
        assert all(BAND_LOW <= rating <= BAND_HIGH for rating in ratings)
        groups = _merged(ratings)
        assert len(groups) >= WANTED_BANDS, (rating_format, groups)
        assert all(size >= RATING_BAND_MINIMUM for size in groups)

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
