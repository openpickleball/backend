"""What an application out of its trial may do with direct matches and
with players' self-reports (#558, ADR 0128).

In its trial it changes none of its direct matches. Out of it, its exact
duplicate confirms a player's pending self-report, it vouches for its own
matches, and it ends a dispute by a void or a correction, never by
confirming. A result that still rests on its players (a trial match, or
one they disputed) never counts on the application's word alone, however
it is sent again. Made-up data only.
"""

from typing import Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchType
from apps.matches.permissions import in_direct_trial, settles_direct_dispute
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    end_direct_trial_for_test,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import Player

pytestmark = pytest.mark.django_db


@pytest.fixture
def in_trial() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def trusted() -> PartnerApplication:
    return direct_application(trial=False)


def _content(players: list[Player], **values: Any) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        **values,
    }


def _send(
    application: PartnerApplication, players: list[Player], **values: Any
) -> Match:
    return record_match(
        submitted_by_application=application,
        **{"match_type": MatchType.LEAGUE, **_content(players, **values)},
    ).match


def _withdraw(application: PartnerApplication) -> None:
    """End the direct approval as a withdrawal does (test setup only)."""
    PartnerApplication.objects.filter(pk=application.pk).update(
        direct_approved_at=None, direct_approved_by=None, direct_trial_ended_at=None
    )


# Permissions.


def test_the_trial_is_read_from_the_database(in_trial: PartnerApplication) -> None:
    stale = PartnerApplication.objects.get(pk=in_trial.pk)
    assert in_direct_trial(in_trial)

    end_direct_trial_for_test(in_trial)

    assert not in_direct_trial(stale)
    assert not in_direct_trial(approved_application())


def test_the_app_settles_a_dispute_on_its_direct_match_only_out_of_its_trial(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _send(in_trial, players)
    assert not settles_direct_dispute(in_trial, match)

    end_direct_trial_for_test(in_trial)

    assert settles_direct_dispute(in_trial, match)


def test_the_app_settles_no_other_dispute(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    own = _send(trusted, players)
    event = EventFactory.create(organizer=verified_organizer())
    of_event = MatchFactory.create(
        by_application=True, submitted_by_application=trusted, event=event
    )
    with_club = MatchFactory.create(
        direct=True, submitted_by_application=trusted, club=ClubFactory.create()
    )

    for match in (of_event, with_club, MatchFactory.create(), Match()):
        assert not settles_direct_dispute(trusted, match)
    for actor in (
        direct_application(trial=False),
        players[0].account,
        UserFactory.create(),
    ):
        assert not settles_direct_dispute(actor, own)
    _withdraw(trusted)
    assert not settles_direct_dispute(trusted, own)
