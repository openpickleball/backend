"""A rerun of ``sandbox_setup`` after the first run's replay failed (#74).

The first run commits the seed, then rebuilds the ratings. When that
replay fails or the process is killed, the next run finds the sandbox
seeded, and must still compute the ratings rather than leave none.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.ratings.models import RatingReplay, RatingState
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


class _Killed(Exception):
    pass


def _fail() -> None:
    raise _Killed


@override_settings(OPEN_SANDBOX=True, DEBUG=True)
def test_a_rerun_computes_the_ratings_a_failed_run_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(seed, "recompute_ratings", _fail)
        with pytest.raises(_Killed):
            call_command("sandbox_setup", stdout=StringIO())
    assert seed.is_seeded()
    assert not RatingReplay.objects.exists()
    assert not RatingState.objects.exists()

    call_command("sandbox_setup", stdout=StringIO())

    assert RatingReplay.objects.exists()
    assert RatingState.objects.exists()
