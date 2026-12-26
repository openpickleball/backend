"""Why a win would lower a rating is said truly for an underdog too (#736).

The text said the player was "expected to win by more". The engine compares
shares of points, so an underdog who wins a best of 3 with fewer points than
the other team can lose rating too, and was never expected to win by more.
Made-up data only.
"""

from datetime import timedelta

import open_engine
import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.test_match_prediction_api import live_state, signed_in
from apps.ratings.tests.test_rating_simulation_api import ask, params, store_snapshot
from apps.ratings.tests.test_rating_simulation_engine import CONFIG, engine_match

pytestmark = pytest.mark.django_db


@override_settings(RATING_SIMULATIONS_ENABLED=True)
def test_an_underdogs_win_with_fewer_points_is_explained_by_its_share() -> None:
    cache.clear()
    me, rival = PlayerFactory.create(), PlayerFactory.create()
    mine, theirs = str(me.public_code), str(rival.public_code)
    engine = open_engine.RatingEngine(CONFIG)
    # A narrow loss makes the caller a slight underdog.
    engine.record(
        engine_match(
            "earlier",
            (mine,),
            (theirs,),
            (9, 11),
            played_on=timezone.now().date() - timedelta(days=1),
        )
    )
    share = engine.predict_point_share(
        (mine,), (theirs,), open_engine.RatingFormat.SINGLES
    )
    assert 22 / 51 < share < 0.5
    store_snapshot(engine)
    for player in (me, rival):
        live_state(player, RatingFormat.SINGLES)

    body = ask(
        signed_in(me.account),
        params([me], [rival], games=["11-9", "0-11", "11-9"], best_of=3),
    ).json()

    assert body["change"] < 0
    assert body["explanation"] == (
        "Your rating follows the share of points you win. You were expected to "
        "win a larger share, so this win would lower it slightly."
    )
