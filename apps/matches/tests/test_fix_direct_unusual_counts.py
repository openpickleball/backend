"""An app's direct matches leave the flags on its Event matches alone (#555).

Criterion 12: the Organizer review and Re-reviews count the unusual
submission flags on an Organizer's Event matches, so an Event match from
an application with direct authority must be flagged exactly as before
#555. Its application counts (``first_matches`` since ``approved_at`` and
``daily_volume``) leave out the app's direct matches; only a direct
match's own counts take them (decision D4). Made-up data only.
"""

from typing import Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.models import (
    FlagReason,
    FlagRule,
    Match,
    MatchFlag,
    MatchFormat,
    MatchType,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def direct(event: Event) -> PartnerApplication:
    application = direct_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return application


def _record(application: PartnerApplication, **kwargs: Any) -> Match:
    players = [PlayerFactory.create() for _ in range(4)]
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_application=application,
        **kwargs,
    ).match


def _rules(match: Match) -> set[str]:
    return set(
        MatchFlag.objects.filter(
            match=match, reason=FlagReason.UNUSUAL_SUBMISSION
        ).values_list("rule", flat=True)
    )


def test_direct_volume_never_flags_the_apps_event_match(
    direct: PartnerApplication, event: Event, settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_DAILY_MATCHES = 1
    _record(direct, match_type=MatchType.TOURNAMENT)
    _record(direct, match_type=MatchType.LEAGUE)

    event_match = _record(direct, event=event)

    assert FlagRule.DAILY_VOLUME not in _rules(event_match)


def test_direct_matches_never_use_up_the_apps_first_matches_for_events(
    direct: PartnerApplication, event: Event, settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_FIRST_MATCHES = 1
    # A member uses up the Organizer's own count, so only the app's count
    # can fire on the app's Event match.
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    players = [PlayerFactory.create() for _ in range(4)]
    record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    )
    _record(direct, match_type=MatchType.TOURNAMENT)

    event_match = _record(direct, event=event)

    # Its first Event match, as before #555: the direct match did not use
    # up the app's count.
    assert FlagRule.FIRST_MATCHES in _rules(event_match)


def test_a_direct_match_still_counts_the_apps_event_matches(
    direct: PartnerApplication, event: Event, settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_DAILY_MATCHES = 1
    _record(direct, event=event)

    direct_match = _record(direct, match_type=MatchType.TOURNAMENT)

    assert FlagRule.DAILY_VOLUME in _rules(direct_match)
