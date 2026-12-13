"""``Match.application_trial`` (#557, ADR 0128).

True only for a match with no Event that a Partner Application sent, set
once at creation. It is kept apart from ``organizer_trial``, which needs
an Event. Made-up data only.
"""

import pytest
from django.db import IntegrityError, transaction

from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

CONSTRAINT = "matches_match_application_trial_is_direct"


def test_a_match_is_not_an_application_trial_match_by_default() -> None:
    field = Match._meta.get_field("application_trial")

    assert MatchFactory.create(direct=True).application_trial is False
    assert not field.editable
    # Code from before the column can still insert a match.
    db_default: object = field.db_default
    assert db_default is False


def test_a_direct_match_may_be_a_trial_match() -> None:
    match = MatchFactory.create(direct=True, application_trial=True)

    assert Match.objects.get(pk=match.pk).application_trial is True


@pytest.mark.parametrize("by_application", [False, True])
def test_a_match_with_an_event_never_is(by_application: bool) -> None:
    with transaction.atomic(), pytest.raises(IntegrityError, match=CONSTRAINT):
        MatchFactory.create(
            by_application=by_application,
            event=EventFactory.create(),
            application_trial=True,
        )


def test_a_players_own_submission_never_is() -> None:
    with transaction.atomic(), pytest.raises(IntegrityError, match=CONSTRAINT):
        MatchFactory.create(application_trial=True)
