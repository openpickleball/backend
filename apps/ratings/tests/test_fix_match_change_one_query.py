"""A match's rating change and its text come from one query (#501).

``own_match_change()`` decided from one query whether the match counts and
has a stored update, and read the number with a second. A live update, a
replay, or a dispute that committed in between made the two disagree: a
number beside "We can't explain this change." with no hidden player, or a
text for a match that no longer counts. Made-up data only.
"""

import pytest
from django.contrib.auth import get_user_model
from pytest_django import DjangoAssertNumQueries

from apps.matches.models import MatchStatus, Team
from apps.matches.tests.factories import raw_update
from apps.ratings.explanations import (
    CANNOT_EXPLAIN,
    NO_CHANGE,
    OwnMatchChange,
    own_match_change,
)
from apps.ratings.match_changes import MatchRatingChange
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_match_update

pytestmark = pytest.mark.django_db

CHANGE = MatchRatingChange(delta=0.12, provisional=True)


@pytest.mark.parametrize("counted", [True, False], ids=["counts", "voided"])
@pytest.mark.parametrize("hidden", [False, True], ids=["shown", "hidden"])
@pytest.mark.parametrize("rated", [True, False], ids=["rated", "no_update"])
def test_every_case_is_decided_by_one_query(
    django_assert_num_queries: DjangoAssertNumQueries,
    rated: bool,
    hidden: bool,
    counted: bool,
) -> None:
    match, players = saved_match()
    me, rival = players[Team.A][0], players[Team.B][0]
    account = me.account
    if rated:
        make_match_update(
            match,
            None,
            {me: (3.5, 50.0)},
            rating_format=match.format,
            deltas={me: 0.12},
            actual_a=0.7,
        )
    if hidden:
        get_user_model().objects.filter(pk=rival.account_id).update(is_active=False)
    if not counted:
        raw_update(match, status=MatchStatus.VOIDED)

    with django_assert_num_queries(1):
        found = own_match_change(me, account, match)

    if not counted:
        assert found == OwnMatchChange(change=None, explanation=None)
    elif not rated:
        assert found == OwnMatchChange(change=None, explanation=NO_CHANGE)
    elif hidden:
        assert found == OwnMatchChange(change=CHANGE, explanation=CANNOT_EXPLAIN)
    else:
        assert found.change == CHANGE
        assert found.explanation not in (None, NO_CHANGE, CANNOT_EXPLAIN)
