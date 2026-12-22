"""The emails about a void nobody can settle now do not call it final (#761).

An Organizer back in its trial, or no longer verified, may settle the
dispute again while it is still open. So the void notice, the void dispute
notice, and the digest say that the organizer cannot bring the match back
right now, for a trial match as well. Made-up data only.
"""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.mail import EmailMultiAlternatives

from apps.clubs.tests.factories import verified_organizer
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.emails import (
    DigestLine,
    render_notice_digest,
    render_void_dispute_notice,
    render_void_notice,
)
from apps.matches.models import Match, Team
from apps.matches.tests.void_dispute_builders import (
    REASON,
    back_to_trial,
    event_match,
    member_of,
)
from apps.matches.workflow import dispute_void, void_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db

RIGHT_NOW = "The organizer cannot bring this match back right now"
FINAL = "so the void stands"


def _voided(players: list[Player], *, trial_match: bool) -> Match:
    """A trial match, or an ordinary one whose Organizer is back in its trial."""
    event: Event = EventFactory.create(organizer=verified_organizer(trial=trial_match))
    member = member_of(event)
    match = event_match(event, players, member)
    void_match(
        match, actor=member, reason=REASON, as_organizer=True, upload=trial_match
    )
    if not trial_match:
        back_to_trial(event.organizer)
    stored = Match.objects.get(pk=match.pk)
    assert stored.organizer_trial is trial_match
    return stored


def _check(message: EmailMultiAlternatives) -> None:
    assert_clean_message(message)
    [alternative] = message.alternatives
    for body in (str(message.body), str(alternative[0])):
        assert RIGHT_NOW in body
        assert FINAL not in body


@pytest.mark.parametrize("trial_match", [True, False])
def test_the_void_notice_says_right_now(
    players: list[Player], trial_match: bool
) -> None:
    match = _voided(players, trial_match=trial_match)

    _check(render_void_notice(players[0].account, match, team=Team.A))


@pytest.mark.parametrize("trial_match", [True, False])
def test_the_void_dispute_emails_say_right_now(
    players: list[Player], trial_match: bool
) -> None:
    match = _voided(players, trial_match=trial_match)
    dispute_void(match, actor=players[0].account)
    account = players[1].account
    ends_on = datetime.now(UTC).date() + timedelta(days=30)

    _check(render_void_dispute_notice(account, match, team=Team.A, ends_on=ends_on))
    line = DigestLine(match, Team.A, ends_on)
    _check(render_notice_digest(account, {"match_void_disputed": [line]}))
