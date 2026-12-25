"""What a score that a dispute took away leaves alone (#712, ADR 0148).
Made-up data only."""

import pytest
from django.test.utils import CaptureQueriesContext

from apps.matches.models import Match
from apps.matches.repeats import disputed_away
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import S1, S2, S3
from apps.matches.tests.test_fix_score_after_its_dispute import REASON, Case
from apps.matches.workflow import edit_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def case() -> Case:
    return Case()


def test_a_match_that_stood_first_keeps_its_place_when_its_court_is_corrected(
    case: Case,
) -> None:
    case.file((S1, 1), (S1, 2))
    first, second = Match.objects.order_by("pk")
    case.dispute(second)
    case.correct(second)
    assert case.counted_scores() == sorted([S1, S2])

    edit_match(
        first,
        actor=case.member,
        reason=REASON,
        as_organizer=True,
        location="Made-up court",
        **case.content(S1),
    )

    assert case.counted_scores() == sorted([S1, S2])


def test_a_day_with_no_correction_and_no_void_costs_no_query(
    case: Case, django_assert_num_queries: CaptureQueriesContext
) -> None:
    case.file((S1, 1), (S3, 2))
    matches = list(Match.objects.prefetch_related("participants"))
    keys = [player.pk for player in case.players]

    with django_assert_num_queries(0):  # type: ignore[operator]
        assert not disputed_away(matches, keys[:2], keys[2:], WORKFLOW_PLAYED_ON)
