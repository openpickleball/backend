"""Review fix (issue #174): peaks come only from the current parameter set.

A recompute under a new engine config writes replay rows with another
``parameter_fingerprint``. Ratings on different parameter sets are not
comparable, so a peak counts only replay rows whose fingerprint equals
the player's current rating's in that format. Made-up data only.
"""

from datetime import date, timedelta

import pytest

from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.peaks import peak_ratings
from apps.ratings.tests.factories import make_history, make_replay, make_state

pytestmark = pytest.mark.django_db

TODAY = date(2026, 11, 29)


def test_a_replay_on_an_older_parameter_set_is_never_a_peak() -> None:
    player = PlayerFactory.create()
    make_state(player, rating=1450.0, parameter_fingerprint="new")
    as_of = TODAY - timedelta(days=30)
    make_history(
        player,
        rating=1600.0,
        calculated_as_of=as_of,
        parameter_fingerprint="old",
        replay=make_replay(as_of=as_of, parameter_fingerprint="old"),
    )
    current = make_history(
        player,
        rating=1450.0,
        calculated_as_of=TODAY,
        parameter_fingerprint="new",
        replay=make_replay(as_of=TODAY, parameter_fingerprint="new"),
    )

    found = peak_ratings(player, window_days=365, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak == current
    assert peaks.lifetime_high == current
