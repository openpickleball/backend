"""Recording and correcting direct matches in and out of the application's
trial (#557, ADR 0128).

In its trial, an application's direct match is a trial match: pending,
with one ``match.trial_record`` event, and it counts only once a player
on each team confirms it. Nothing the application sends confirms it: not
the match itself, its correction, or an exact duplicate. Out of its
trial, a new direct match is created confirmed and counts at once, with
the recorded match notice. Made-up data only.
"""

from typing import Any
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches import services
from apps.matches.models import (
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import (
    direct_application,
    end_direct_trial_for_test,
    mark_confirmed,
)
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    edit_match,
)
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER_GAMES = ((11, 1), (11, 2))


@pytest.fixture
def in_trial() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def trusted() -> PartnerApplication:
    return direct_application(trial=False)


def _teams(players: list[Player]) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "played_on": WORKFLOW_PLAYED_ON,
    }


def _record(
    application: PartnerApplication, players: list[Player], **kwargs: Any
) -> Match:
    values: dict[str, Any] = {
        "games": WORKFLOW_GAMES,
        "match_type": MatchType.LEAGUE,
        **kwargs,
    }
    return record_match(
        **_teams(players), submitted_by_application=application, **values
    ).match


def _correct(
    match: Match, application: PartnerApplication, players: list[Player]
) -> Match:
    return edit_match(match, actor=application, **_teams(players), games=OTHER_GAMES)


def _events(match: Match, action: str) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=action,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        )
    )


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _player_confirms(match: Match, *players: Player) -> None:
    for player in players:
        confirm_match(match, actor=player.account)


# In the trial.


def test_a_trial_match_is_pending_and_audited(
    in_trial: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    match = _record(in_trial, players)

    match.refresh_from_db()
    assert match.application_trial is True
    assert match.organizer_trial is False
    assert match.status == MatchStatus.PENDING
    assert not match.is_counted()
    assert signals.confirmed == []
    assert _events(match, AuditAction.MATCH_CONFIRM) == []
    [event] = _events(match, AuditAction.MATCH_TRIAL_RECORD)
    assert event.actor_application_id == in_trial.pk
    assert event.actor_user_id is None
    assert event.after == {"status": "pending", "rule": "trial"}


def test_a_player_on_each_team_makes_it_count(
    in_trial: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    match = _record(in_trial, players)

    _player_confirms(match, players[0], players[1])
    assert _status(match) == MatchStatus.PENDING
    _player_confirms(match, players[2])

    assert _status(match) == MatchStatus.CONFIRMED
    assert match.is_counted()
    assert signals.confirmed == [match.pk]


def test_the_application_cannot_confirm_it(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _record(in_trial, players)

    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=in_trial)

    assert _status(match) == MatchStatus.PENDING


@pytest.mark.parametrize("ended", [False, True], ids=["in_trial", "trial_ended"])
def test_no_exact_duplicate_confirms_a_trial_match(
    ended: bool, in_trial: PartnerApplication, event: Event, players: list[Player]
) -> None:
    """Not the application's own (also once its trial ended), another
    application's, a player's, or a verified Organizer's."""
    match = _record(in_trial, players)
    if ended:
        end_direct_trial_for_test(in_trial)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    submissions: list[dict[str, Any]] = [
        {"submitted_by_application": in_trial, "match_type": MatchType.LEAGUE},
        {
            "submitted_by_application": direct_application(trial=False),
            "match_type": MatchType.LEAGUE,
        },
        {"submitted_by_user": players[0].account},
        {"submitted_by_user": member, "event": event},
    ]

    for submission in submissions:
        with pytest.raises(DuplicateMatchError):
            record_match(**_teams(players), games=WORKFLOW_GAMES, **submission)

    assert _status(match) == MatchStatus.PENDING
    assert Match.objects.count() == 1


@pytest.mark.parametrize("confirmed", [False, True])
def test_a_correction_of_a_trial_match_is_a_pending_trial_match(
    confirmed: bool,
    in_trial: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(in_trial, players)
    if confirmed:
        _player_confirms(match, players[0], players[2])
    end_direct_trial_for_test(in_trial)
    signals.confirmed.clear()

    corrected = _correct(match, in_trial, players)

    corrected.refresh_from_db()
    assert corrected.application_trial is True
    assert corrected.status == MatchStatus.PENDING
    assert signals.confirmed == []
    # The old match's confirmations do not carry over.
    _player_confirms(corrected, players[0])
    assert _status(corrected) == MatchStatus.PENDING


def test_no_correction_is_made_in_a_new_trial(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _record(trusted, players)
    # Withdrawn and approved again: a new trial.
    trusted.direct_trial_ended_at = None
    trusted.direct_approved_at = timezone.now()
    trusted.save(update_fields=["direct_trial_ended_at", "direct_approved_at"])

    with pytest.raises(MatchStateError):
        _correct(match, trusted, players)

    assert _status(match) == MatchStatus.CONFIRMED
    assert Match.objects.count() == 1


# Out of the trial.


def test_a_match_out_of_the_trial_is_confirmed_at_once(
    trusted: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    with (
        mock.patch.object(services, "schedule_recorded_notice") as recorded,
        mock.patch.object(services, "schedule_trial_notice") as trial,
    ):
        match = _record(trusted, players)

    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED
    assert match.application_trial is False
    assert match.match_type == MatchType.LEAGUE
    assert match.is_counted()
    assert signals.confirmed == [match.pk]
    [event] = _events(match, AuditAction.MATCH_CONFIRM)
    assert event.actor_application_id == trusted.pk
    assert event.before is None
    assert event.after == {"status": "confirmed"}
    assert _events(match, AuditAction.MATCH_TRIAL_RECORD) == []
    recorded.assert_called_once()
    trial.assert_not_called()


def test_a_match_out_of_the_trial_still_gets_the_unusual_flags(
    trusted: PartnerApplication, players: list[Player], settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_FIRST_MATCHES = 1
    match = _record(trusted, players)

    assert MatchFlag.objects.filter(match=match, rule="first_matches").exists()


def test_a_near_duplicate_out_of_the_trial_is_held_by_a_confirmed_report(
    trusted: PartnerApplication, pending: Match, players: list[Player]
) -> None:
    match = _record(trusted, players, games=OTHER_GAMES)

    assert match.status == MatchStatus.CONFIRMED
    assert match.is_counted()
    mark_confirmed(pending)
    assert not match.is_counted()


def test_out_of_the_trial_it_confirms_a_players_pending_match(
    trusted: PartnerApplication, pending: Match, players: list[Player]
) -> None:
    """The project owner's decision on #558; its limits are in
    ``test_direct_after_trial.py``."""
    recorded = _record(trusted, players)

    assert recorded == pending
    assert _status(pending) == MatchStatus.CONFIRMED


def test_its_exact_duplicate_is_refused(
    trusted: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    match = _record(trusted, players)

    with pytest.raises(DuplicateMatchError) as error:
        _record(trusted, players)

    assert error.value.existing_code == match.public_code
    assert signals.confirmed == [match.pk]


def test_a_correction_of_a_confirmed_match_stays_confirmed(
    trusted: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    match = _record(trusted, players)
    with mock.patch.object(services, "schedule_recorded_notice") as recorded:
        corrected = _correct(match, trusted, players)

    corrected.refresh_from_db()
    assert corrected.status == MatchStatus.CONFIRMED
    assert corrected.application_trial is False
    assert corrected.is_counted()
    assert signals.confirmed == [match.pk]
    recorded.assert_called_once()


def test_players_dispute_a_confirmed_direct_match(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _record(trusted, players)

    dispute_match(match, actor=players[3].account)

    assert _status(match) == MatchStatus.DISPUTED


def test_a_batch_tells_nobody_per_match(
    trusted: PartnerApplication, in_trial: PartnerApplication
) -> None:
    with (
        mock.patch.object(services, "schedule_recorded_notice") as recorded,
        mock.patch.object(services, "schedule_trial_notice") as trial,
    ):
        for application in (trusted, in_trial):
            batch = SubmissionBatch.objects.create(submitted_by_application=application)
            _record(
                application,
                [PlayerFactory.create() for _ in range(4)],
                submission_batch=batch,
            )

    recorded.assert_not_called()
    trial.assert_not_called()


def test_a_suspended_and_unsuspended_application_keeps_its_place(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    for suspended_at in (timezone.now(), None):
        trusted.suspended_at = suspended_at
        trusted.save(update_fields=["suspended_at"])

    assert _record(trusted, players).status == MatchStatus.CONFIRMED
