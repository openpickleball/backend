"""A prediction from a stale rating is a plain HttpError 503 (#261).

A view never builds an error body by hand (``.claude/rules/api.md``). A
stored rating from another engine version, config version, or parameter
fingerprint gets the 503 every other unavailable answer gets: code
``error`` and fixed text. No code of its own is registered. Made-up data
only.
"""

import pytest
from django.test import override_settings

from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.schemas import PREDICTION_UNAVAILABLE_MESSAGE
from apps.ratings.tests.test_match_prediction_api import (
    ask,
    live_state,
    signed_in,
    singles_params,
)
from config.error_codes import NOT_PARTNER_CODES

pytestmark = pytest.mark.django_db


@override_settings(MATCH_PREDICTIONS_ENABLED=True)
@pytest.mark.parametrize(
    "field", ["engine_version", "config_version", "parameter_fingerprint"]
)
def test_a_stale_rating_gets_the_plain_503(field: str) -> None:
    me, rival = PlayerFactory.create(), PlayerFactory.create()
    live_state(me, RatingFormat.SINGLES)
    live_state(rival, RatingFormat.SINGLES, **{field: "made-up-label"})

    response = ask(signed_in(me.account), **singles_params(me, rival))

    assert response.status_code == 503
    assert response.json() == {
        "code": "error",
        "message": PREDICTION_UNAVAILABLE_MESSAGE,
        "errors": [],
    }
    assert "no-store" in response["Cache-Control"]


def test_no_code_of_its_own_is_registered() -> None:
    assert "prediction_unavailable" not in NOT_PARTNER_CODES
