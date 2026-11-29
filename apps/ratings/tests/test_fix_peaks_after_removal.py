"""Review fix (issue #174): a removed rating's peaks do not come back.

When a replay removes a rating (a ``removed`` history row) and a later
replay rates the player in that format again, only replay rows written
after the latest removal count toward the peaks. Made-up data only.
"""

from datetime import date, timedelta

import pytest

from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.peaks import peak_ratings
from apps.ratings.tests.factories import make_history, make_replay, make_state

pytestmark = pytest.mark.django_db

TODAY = date(2026, 11, 29)


def test_rows_before_the_latest_removal_are_never_a_peak() -> None:
    player = PlayerFactory.create()
    before = TODAY - timedelta(days=30)
    make_history(
        player,
        rating_format=RatingFormat.SINGLES,
        rating=1700.0,
        calculated_as_of=before,
        replay=make_replay(as_of=before),
    )
    removed_on = TODAY - timedelta(days=20)
    make_history(
        player,
        kind=RatingChangeKind.REMOVED,
        rating_format=RatingFormat.SINGLES,
        rating=1700.0,
        calculated_as_of=before,
        replay=make_replay(as_of=removed_on),
    )
    make_state(player, rating_format=RatingFormat.SINGLES, rating=1300.0)
    again = make_history(
        player,
        rating_format=RatingFormat.SINGLES,
        rating=1300.0,
        calculated_as_of=TODAY,
        replay=make_replay(as_of=TODAY),
    )

    found = peak_ratings(player, window_days=365, today=TODAY)

    peaks = found.formats[RatingFormat.SINGLES]
    assert peaks.window_peak == again
    assert peaks.lifetime_high == again
