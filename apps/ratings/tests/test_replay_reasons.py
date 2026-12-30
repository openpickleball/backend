"""Why a replay ran, stored on its ``RatingReplay`` (#812).

A replay's requests are deleted with it, so the row keeps their distinct
reasons. A recompute has a reason of its own. Made-up data only.
"""

from datetime import date

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.players.models import GenderDivision
from apps.ratings.models import (
    RECOMPUTE,
    REPLAY_REASONS,
    RatingReplay,
    RatingReplayRequest,
    ReplayReason,
)
from apps.ratings.services import recompute_ratings, record_replay, replay_ratings
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_replay, replay_provenance

pytestmark = pytest.mark.django_db

AS_OF = date(2026, 3, 31)
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


@pytest.fixture(autouse=True)
def _one_counted_match() -> None:
    saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=date(2026, 3, 1),
    )


def _request(*reasons: ReplayReason) -> None:
    for reason in reasons:
        RatingReplayRequest.objects.create(
            earliest_date=date(2026, 3, 1), reason=reason
        )


def test_a_replay_stores_each_reason_of_its_requests_once() -> None:
    _request(ReplayReason.VOID, ReplayReason.LATE, ReplayReason.VOID)

    replay_ratings(as_of=AS_OF)

    assert RatingReplay.objects.get().reasons == ["late", "void"]


def test_a_recompute_adds_its_own_reason_to_those_of_the_requests_it_takes() -> None:
    _request(ReplayReason.SCHEDULED)

    recompute_ratings()
    recompute_ratings()

    stored = RatingReplay.objects.order_by("pk").values_list("reasons", flat=True)
    assert list(stored) == [["recompute", "scheduled"], ["recompute"]]


def test_record_replay_stores_no_reasons_by_default() -> None:
    """As for a replay from before the field, and one that the release before
    stores after a rollback."""
    assert record_replay(replay_provenance()).reasons is None


def test_the_reasons_are_those_of_a_request_and_the_recompute() -> None:
    assert (*ReplayReason.values, RECOMPUTE) == REPLAY_REASONS

    make_replay(reasons=list(REPLAY_REASONS))


def test_no_other_reason_can_be_stored() -> None:
    with pytest.raises(ValidationError) as refused:
        record_replay(replay_provenance(), reasons=["made up"])
    assert "made up" not in str(refused.value)

    with pytest.raises(IntegrityError), transaction.atomic():
        make_replay(reasons=["void", "made up"])
