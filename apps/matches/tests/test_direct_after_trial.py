"""What an application out of its trial may do with direct matches and
with players' self-reports (#558, ADR 0128).

In its trial it changes none of its direct matches. Out of it, its exact
duplicate confirms a player's pending self-report, it vouches for its own
matches, and it ends a dispute by a void or a correction, never by
confirming. What it sends again after a result came to rest on its players
(a trial match, or one they disputed) waits for them too. A near copy that
already counted before the dispute stays, and its players can dispute it.
Made-up data only.
"""

from datetime import date, datetime, timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import emails, notices, services
from apps.matches.models import (
    FlagResolution,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    MatchVouch,
    SubmissionBatch,
)
from apps.matches.permissions import (
    MatchActionDenied,
    VouchLevel,
    in_direct_trial,
    settles_direct_dispute,
    vouch_level,
)
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    RecordedMatch,
    record_match,
)
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    end_direct_trial_for_test,
    raw_update,
)
from apps.matches.workflow import (
    MatchStateError,
    MyMatchState,
    ReasonRefused,
    ReasonRequired,
    confirm_match,
    dispute_match,
    edit_match,
    expire_disputes_and_holds,
    expire_unconfirmed_matches,
    matches_vouched_at_own_level,
    my_matches,
    resolve_dispute,
    void_match,
    vouch_for_match,
    withdraw_dispute,
)
from apps.partners.approval import revoke_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
    reviewer,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER_GAMES = ((11, 1), (11, 2))
REASON = "Made-up reason."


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


def _new_trial(application: PartnerApplication) -> None:
    """Start another trial, as a withdrawal and a new approval do."""
    PartnerApplication.objects.filter(pk=application.pk).update(
        direct_approved_at=timezone.now(), direct_trial_ended_at=None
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


# In its trial, the app changes none of its direct matches (criterion 5).


def _written() -> tuple[int, int, int]:
    return Match.objects.count(), AuditEvent.objects.count(), MatchFlag.objects.count()


def _confirm(match: Match, *players: Player) -> None:
    for player in players:
        confirm_match(match, actor=player.account)


def _in_status(
    application: PartnerApplication, players: list[Player], status: str
) -> Match:
    """A match sent in the trial, brought to ``status`` by its players."""
    match = _send(application, players)
    if status in ("confirmed", "disputed_after_it_counted"):
        _confirm(match, players[0], players[2])
    if status.startswith("disputed"):
        dispute_match(match, actor=players[3].account)
    match.refresh_from_db()
    return match


STATUSES = ["pending", "confirmed", "disputed", "disputed_after_it_counted"]


@pytest.mark.parametrize("reason", ["", "Made-up reason."])
@pytest.mark.parametrize("status", STATUSES)
def test_in_its_trial_the_app_changes_no_trial_match(
    status: str, reason: str, in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _in_status(in_trial, players, status)
    before, stored = _written(), match.status

    with pytest.raises(MatchStateError):
        void_match(match, actor=in_trial, reason=reason)
    with pytest.raises(MatchStateError):
        edit_match(
            match,
            actor=in_trial,
            reason=reason,
            **_content(players, games=OTHER_GAMES),
        )

    assert _written() == before
    match.refresh_from_db()
    assert match.status == stored


@pytest.mark.parametrize("disputed", [False, True])
def test_in_a_new_trial_the_app_changes_no_older_match(
    disputed: bool, trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)
    if disputed:
        dispute_match(match, actor=players[3].account)
    _new_trial(trusted)
    before = _written()

    with pytest.raises(MatchStateError):
        void_match(match, actor=trusted)
    with pytest.raises(MatchStateError):
        edit_match(match, actor=trusted, **_content(players, games=OTHER_GAMES))

    assert _written() == before


def test_a_trial_refusal_comes_before_validation(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _send(in_trial, players)

    with pytest.raises(MatchStateError):
        edit_match(match, actor=in_trial, **_content(players, games=((1, 1),)))


def test_in_its_trial_the_app_resolves_no_dispute(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _in_status(in_trial, players, "disputed")

    for outcome in (MatchStatus.VOIDED, MatchStatus.CONFIRMED):
        with pytest.raises(MatchActionDenied):
            resolve_dispute(match, actor=in_trial, outcome=outcome, reason="Made-up.")


# Out of its trial, the app ends a dispute by a void or a correction
# (criterion 6).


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


def _disputed(application: PartnerApplication, players: list[Player]) -> Match:
    """A match that counted at once, then was disputed."""
    match = _send(application, players)
    assert match.status == MatchStatus.CONFIRMED
    return dispute_match(match, actor=players[3].account)


def test_the_app_voids_its_disputed_match_with_a_reason(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)

    void_match(match, actor=trusted, reason=REASON)

    assert _status(match) == MatchStatus.VOIDED
    [event] = _events(match, AuditAction.DISPUTE_OUTCOME)
    assert event.actor_application_id == trusted.pk
    assert event.before == {"status": "disputed"}
    assert event.after == {"status": "voided"}
    assert event.reason == REASON
    assert _events(match, AuditAction.MATCH_VOID) == []


def test_after_its_trial_the_app_voids_a_disputed_trial_match(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _in_status(in_trial, players, "disputed")
    end_direct_trial_for_test(in_trial)

    void_match(match, actor=in_trial, reason=REASON)

    assert _status(match) == MatchStatus.VOIDED


@pytest.mark.parametrize("games", [WORKFLOW_GAMES, OTHER_GAMES], ids=["same", "other"])
def test_a_correction_of_a_disputed_match_waits_for_its_players(
    games: Any,
    trusted: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _disputed(trusted, players)
    signals.confirmed.clear()

    with mock.patch.object(services, "schedule_trial_notice") as asked:
        corrected = edit_match(
            match, actor=trusted, reason=REASON, **_content(players, games=games)
        )

    corrected.refresh_from_db()
    assert corrected.status == MatchStatus.PENDING
    assert corrected.application_trial is True
    asked.assert_called_once()
    assert signals.confirmed == []
    assert _status(match) == MatchStatus.VOIDED
    [event] = _events(match, AuditAction.MATCH_EDIT)
    assert event.actor_application_id == trusted.pk
    assert event.before == {"status": "disputed"}
    assert event.reason == REASON
    _confirm(corrected, players[0], players[2])
    assert _status(corrected) == MatchStatus.CONFIRMED


def test_ending_a_dispute_needs_a_reason(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    before = _written()

    with pytest.raises(ReasonRequired):
        void_match(match, actor=trusted)
    with pytest.raises(ReasonRequired):
        edit_match(match, actor=trusted, **_content(players, games=OTHER_GAMES))

    assert _written() == before
    assert _status(match) == MatchStatus.DISPUTED


def test_an_undisputed_match_still_takes_no_reason(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)

    with pytest.raises(ReasonRefused):
        void_match(match, actor=trusted, reason=REASON)
    with pytest.raises(ReasonRefused):
        edit_match(
            match,
            actor=trusted,
            reason=REASON,
            **_content(players, games=OTHER_GAMES),
        )

    assert _status(match) == MatchStatus.CONFIRMED


def test_the_app_never_resolves_a_dispute_as_confirmed(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)

    with pytest.raises(MatchActionDenied):
        resolve_dispute(
            match, actor=trusted, outcome=MatchStatus.CONFIRMED, reason=REASON
        )

    assert _status(match) == MatchStatus.DISPUTED


def test_another_app_ends_no_dispute(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    other = direct_application(trial=False)

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=other, reason=REASON)
    with pytest.raises(MatchActionDenied):
        edit_match(match, actor=other, reason=REASON, **_content(players))
    with pytest.raises(MatchActionDenied):
        resolve_dispute(match, actor=other, outcome=MatchStatus.VOIDED, reason=REASON)

    assert _status(match) == MatchStatus.DISPUTED


# The same result again still waits for its players (criteria 7 and 8).

DAY = timedelta(days=1)


def _after_trial(
    application: PartnerApplication, players: list[Player], status: str = "pending"
) -> Match:
    """A match sent in the trial, in ``status``, after the trial ended."""
    match = _in_status(application, players, status)
    end_direct_trial_for_test(application)
    return match


def _waits(match: Match) -> None:
    """``match`` is a pending trial match, recorded as a repeat."""
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    assert match.application_trial is True
    assert _events(match, AuditAction.MATCH_CONFIRM) == []
    [event] = _events(match, AuditAction.MATCH_TRIAL_RECORD)
    assert event.after == {"status": "pending", "rule": "repeat"}


def _swapped_teams(players: list[Player]) -> dict[str, Any]:
    return {
        "team_a": players[2:],
        "team_b": players[:2],
        "games": tuple((b, a) for a, b in WORKFLOW_GAMES),
    }


# What an app might change in a result it sends again.
RESENDS: dict[str, Any] = {
    "identical": lambda players: {},
    "another_external_id": lambda players: {"external_id": "made-up-resend"},
    "other_scores": lambda players: {"games": OTHER_GAMES},
    "swapped_teams": _swapped_teams,
    "swapped_teams_near_date": lambda players: {
        **_swapped_teams(players),
        "played_on": WORKFLOW_PLAYED_ON + DAY,
    },
    "swapped_partners": lambda players: {
        "team_a": [players[0], players[2]],
        "team_b": [players[1], players[3]],
        "games": OTHER_GAMES,
    },
    "day_before": lambda players: {"played_on": WORKFLOW_PLAYED_ON - DAY},
    "last_near_day": lambda players: {"played_on": WORKFLOW_PLAYED_ON + 30 * DAY},
    "other_label": lambda players: {"match_type": MatchType.TOURNAMENT},
}


@pytest.fixture
def real_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real length of "near" dates, with the age limit still off."""
    monkeypatch.setattr(services, "MATCH_MAX_AGE_DAYS", 30)
    monkeypatch.setattr(services, "earliest_played_on", lambda received_on: date.min)


@pytest.mark.usefixtures("real_window")
@pytest.mark.parametrize("resend", RESENDS)
def test_a_voided_trial_match_sent_again_is_pending(
    resend: str,
    in_trial: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _after_trial(in_trial, players)
    void_match(match, actor=in_trial)

    again = _send(in_trial, players, **RESENDS[resend](players))

    _waits(again)
    assert signals.confirmed == []


@pytest.mark.usefixtures("real_window")
@pytest.mark.parametrize("resend", ["other_scores", "swapped_partners", "day_before"])
@pytest.mark.parametrize("status", STATUSES)
def test_a_copy_sent_before_the_void_is_pending(
    status: str, resend: str, in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players, status)

    copy = _send(in_trial, players, **RESENDS[resend](players))
    void_match(
        match, actor=in_trial, reason=REASON if status.startswith("disputed") else ""
    )

    _waits(copy)
    assert not copy.is_counted()


def test_repeated_voids_and_resends_stay_pending(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players)
    for _ in range(3):
        void_match(match, actor=in_trial)
        match = _send(in_trial, players)
        _waits(match)


def test_a_resend_counts_once_its_players_confirm_it(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players)
    void_match(match, actor=in_trial)
    again = _send(in_trial, players)

    _confirm(again, players[1], players[2])

    assert _status(again) == MatchStatus.CONFIRMED


def test_a_disputed_match_voided_and_sent_again_is_pending(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    void_match(match, actor=trusted, reason=REASON)

    _waits(_send(trusted, players))


def test_a_copy_of_a_match_under_dispute_is_pending(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    _disputed(trusted, players)

    _waits(_send(trusted, players, games=OTHER_GAMES))


def test_one_withdrawal_of_two_disputes_is_not_enough(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    dispute_match(match, actor=players[0].account)
    withdraw_dispute(match, actor=players[3].account)
    void_match(match, actor=trusted, reason=REASON)

    _waits(_send(trusted, players))


def test_a_withdrawn_dispute_leaves_the_match_the_apps(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    withdraw_dispute(match, actor=players[3].account)
    void_match(match, actor=trusted)

    assert _send(trusted, players).status == MatchStatus.CONFIRMED


def test_a_resend_in_a_batch_is_pending(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players)
    void_match(match, actor=in_trial)
    batch = SubmissionBatch.objects.create(submitted_by_application=in_trial)

    _waits(_send(in_trial, players, submission_batch=batch))


def test_an_event_match_from_an_organizers_trial_sent_again_is_pending(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    organizer = verified_organizer(trial=True)
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=trusted)
    event = EventFactory.create(organizer=organizer)
    match = record_match(
        submitted_by_application=trusted, event=event, **_content(players)
    ).match
    assert match.organizer_trial is True
    void_match(match, actor=trusted)

    _waits(_send(trusted, players))


# A correction into the refused result.


@pytest.mark.usefixtures("real_window")
@pytest.mark.parametrize("resend", ["identical", "other_scores", "swapped_partners"])
def test_an_unrelated_match_corrected_into_it_is_pending(
    resend: str,
    in_trial: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _after_trial(in_trial, players)
    void_match(match, actor=in_trial)
    others = [PlayerFactory.create() for _ in range(4)]
    unrelated = _send(in_trial, others)
    assert unrelated.status == MatchStatus.CONFIRMED
    signals.confirmed.clear()

    corrected = edit_match(
        unrelated,
        actor=in_trial,
        **_content(players, **RESENDS[resend](players)),
    )

    corrected.refresh_from_db()
    assert corrected.status == MatchStatus.PENDING
    assert corrected.application_trial is True
    assert signals.confirmed == []


def test_after_the_trial_a_correction_of_a_trial_match_is_pending(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players, "confirmed")
    others = [PlayerFactory.create() for _ in range(4)]

    corrected = edit_match(match, actor=in_trial, **_content(others))

    assert corrected.status == MatchStatus.PENDING
    assert corrected.application_trial is True


# A truly new match, and an ordinary correction (criterion 8).


@pytest.mark.usefixtures("real_window")
@pytest.mark.parametrize(
    "change",
    [
        {"games": OTHER_GAMES, "played_on": WORKFLOW_PLAYED_ON + DAY},
        {"played_on": WORKFLOW_PLAYED_ON + 31 * DAY},
        {"played_on": WORKFLOW_PLAYED_ON - 31 * DAY},
    ],
    ids=["other_date_and_scores", "31_days_later", "31_days_earlier"],
)
def test_the_same_teams_in_another_match_count_at_once(
    change: dict[str, Any], in_trial: PartnerApplication, players: list[Player]
) -> None:
    _after_trial(in_trial, players)

    assert _send(in_trial, players, **change).status == MatchStatus.CONFIRMED


def test_other_players_count_at_once(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    _after_trial(in_trial, players)
    substitute = PlayerFactory.create()

    match = _send(in_trial, [*players[:3], substitute])

    assert match.status == MatchStatus.CONFIRMED
    assert match.application_trial is False


def test_another_apps_trial_match_changes_nothing(
    in_trial: PartnerApplication, trusted: PartnerApplication, players: list[Player]
) -> None:
    _send(in_trial, players)

    match = _send(trusted, players, games=OTHER_GAMES)

    assert match.status == MatchStatus.CONFIRMED


def test_the_apps_own_confirmed_match_may_be_voided_and_sent_again(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)
    void_match(match, actor=trusted)

    assert _send(trusted, players).status == MatchStatus.CONFIRMED


def test_a_correction_of_a_confirmed_match_stays_confirmed(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)

    corrected = edit_match(match, actor=trusted, **_content(players, games=OTHER_GAMES))

    assert corrected.status == MatchStatus.CONFIRMED
    assert corrected.application_trial is False


def test_in_the_trial_the_audit_event_names_the_trial(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    _send(in_trial, players)

    again = _send(in_trial, players, games=OTHER_GAMES)

    [event] = _events(again, AuditAction.MATCH_TRIAL_RECORD)
    assert event.after == {"status": "pending", "rule": "trial"}


# An exact duplicate of a player's pending self-report (criteria 1 and 2).


def _record(
    application: PartnerApplication, players: list[Player], **values: Any
) -> RecordedMatch:
    return record_match(
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        **_content(players, **values),
    )


def _report(players: list[Player], **values: Any) -> Match:
    """A player's own pending match, as a submission records it."""
    match = record_match(
        submitted_by_user=players[0].account, **_content(players, **values)
    ).match
    return confirm_match(match, actor=players[0].account)


@pytest.mark.parametrize("swapped", [False, True], ids=["as_reported", "swapped"])
def test_the_apps_duplicate_confirms_a_players_report(
    swapped: bool,
    trusted: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    report = _report(players)
    values = _swapped_teams(players) if swapped else {}

    recorded = _record(trusted, players, external_id="made-up-first", **values)

    assert (recorded.match.pk, recorded.created) == (report.pk, False)
    report.refresh_from_db()
    assert report.status == MatchStatus.CONFIRMED
    assert report.match_type == MatchType.SELF_REPORTED
    assert report.submitted_by_application_id is None
    assert report.is_counted()
    assert signals.confirmed == [report.pk]
    [event] = _events(report, AuditAction.MATCH_CONFIRM)
    assert event.actor_application_id == trusted.pk
    assert event.before == {"status": "pending"}
    assert event.after == {"status": "confirmed", "rule": "direct_duplicate"}
    assert Match.objects.count() == 1


def test_a_retry_of_it_writes_nothing_new(
    trusted: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    report = _report(players)
    _record(trusted, players)
    before = _written()

    again = _record(trusted, players)

    assert (again.match.pk, again.created) == (report.pk, False)
    assert _written() == before
    assert signals.confirmed == [report.pk]


def test_an_event_duplicate_keeps_its_audit_event(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=trusted)
    event = EventFactory.create(organizer=organizer)
    report = _report(players)

    record_match(submitted_by_application=trusted, event=event, **_content(players))

    [confirmed] = _events(report, AuditAction.MATCH_CONFIRM)
    assert confirmed.after == {"status": "confirmed"}


def _refused(
    application: PartnerApplication, players: list[Player], existing: Match
) -> None:
    """The duplicate is refused without a code, and nothing is written."""
    before, status = _written(), _status(existing)

    with pytest.raises(DuplicateMatchError) as error:
        _record(application, players)

    assert error.value.kind == DuplicateKind.DUPLICATE_MATCH
    assert error.value.existing_code is None
    assert _written() == before
    assert _status(existing) == status


def test_in_its_trial_it_confirms_no_report(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    _refused(in_trial, players, _report(players))


def test_a_batch_confirms_no_report(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    batch = SubmissionBatch.objects.create(submitted_by_application=trusted)

    with pytest.raises(DuplicateMatchError):
        _record(trusted, players, submission_batch=batch)

    assert _status(report) == MatchStatus.PENDING


def test_it_confirms_no_disputed_report(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    dispute_match(report, actor=players[2].account)

    _refused(trusted, players, report)


def test_a_report_whose_dispute_was_withdrawn_is_confirmed(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    dispute_match(report, actor=players[2].account)
    withdraw_dispute(report, actor=players[2].account)

    assert _record(trusted, players).match.pk == report.pk
    assert _status(report) == MatchStatus.CONFIRMED


def test_it_confirms_no_report_whose_dispute_was_corrected_away(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players, games=OTHER_GAMES)
    dispute_match(report, actor=players[2].account)
    corrected = edit_match(
        report, actor=players[0].account, as_player=True, **_content(players)
    )
    assert corrected.status == MatchStatus.PENDING

    _refused(trusted, players, corrected)


def test_it_confirms_no_other_apps_pending_match(
    in_trial: PartnerApplication, trusted: PartnerApplication, players: list[Player]
) -> None:
    _refused(trusted, players, _send(in_trial, players))


def test_it_confirms_no_pending_direct_match_without_the_trial_flag(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    """A pending direct match that is not a trial match, which only a raw
    write makes."""
    match = _send(direct_application(trial=False), players)
    raw_update(match, status=MatchStatus.PENDING)

    _refused(trusted, players, match)


def test_it_confirms_no_report_that_repeats_its_own_trial_match(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    """A report of the same match with other scores: the app's own copy
    still waits for the players, so it does not vouch for this one."""
    _after_trial(in_trial, players)
    report = _report(players, games=OTHER_GAMES)
    before = _written()

    with pytest.raises(DuplicateMatchError):
        _record(in_trial, players, games=OTHER_GAMES)

    assert _written() == before
    assert _status(report) == MatchStatus.PENDING


def test_a_report_of_a_voided_trial_match_waits_for_its_players(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players)
    void_match(match, actor=in_trial)

    _refused(in_trial, players, _report(players))


# What its players are told: nothing about an organizer.


def _bodies(account: Any) -> str:
    parts: list[str] = []
    for message in mail.outbox:
        if message.to == [account.email]:
            parts.append(str(message.body))
            parts += [str(html) for html, _ in getattr(message, "alternatives", [])]
    return "\n".join(parts).lower()


def test_the_notice_of_a_confirmed_report_claims_no_organizer(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    with mock.patch.object(services, "schedule_recorded_notice") as scheduled:
        _record(trusted, players)
    scheduled.assert_called_once()

    notices.send_recorded_notice(report.pk)

    for player in players:
        body = _bodies(player.account)
        assert str(report.public_code).lower() in body
        assert "was recorded on open" in body
        assert "organizer" not in body


@pytest.mark.digest_waits
def test_the_digest_of_a_confirmed_report_claims_no_organizer(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    _record(trusted, players)
    other = _report(players, games=OTHER_GAMES, played_on=WORKFLOW_PLAYED_ON + DAY)
    _confirm(other, players[2])
    dispute_match(other, actor=players[0].account)
    notices.send_recorded_notice(report.pk)
    notices.send_dispute_notices(other.pk, "A")

    run_digests()

    body = _bodies(players[2].account)
    assert str(report.public_code).lower() in body
    assert str(other.public_code).lower() in body
    assert "an event organizer recorded" not in body


# Vouching (criteria 3 and 4).


def _counted_report(players: list[Player], **values: Any) -> Match:
    report = _report(players, **values)
    confirm_match(report, actor=players[2].account)
    report.refresh_from_db()
    return report


def _flag(later: Match, earlier: Match) -> MatchFlag:
    return MatchFlag.objects.get(match=later, duplicate_of=earlier)


@pytest.fixture
def held(
    trusted: PartnerApplication, players: list[Player]
) -> tuple[Match, Match, MatchFlag]:
    """The app's confirmed match, held with a player's counted report of
    other scores."""
    report = _counted_report(players, games=OTHER_GAMES)
    match = _send(trusted, players)
    assert match.status == MatchStatus.CONFIRMED
    assert not match.is_counted()
    return match, report, _flag(match, report)


def test_the_app_vouches_for_its_own_match(
    held: tuple[Match, Match, MatchFlag],
    trusted: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match, report, flag = held
    signals.changed.clear()
    assert vouch_level(trusted, match) is VouchLevel.ORGANIZER

    vouch_for_match(match, actor=trusted)

    [row] = MatchVouch.objects.filter(match=match)
    assert (row.flag_id, row.application_id, row.account_id) == (
        flag.pk,
        trusted.pk,
        None,
    )
    [event] = AuditEvent.objects.filter(action=AuditAction.MATCH_VOUCH)
    assert event.actor_application_id == trusted.pk
    assert not Match.objects.get(pk=match.pk).is_counted()

    vouch_for_match(report, actor=players[0].account)
    vouch_for_match(report, actor=players[3].account)

    flag.refresh_from_db()
    assert flag.resolution == FlagResolution.APPROVED
    assert Match.objects.get(pk=match.pk).is_counted()
    assert Match.objects.get(pk=report.pk).is_counted()
    assert signals.changes(match) == [MatchChange.RELEASE]
    assert signals.changes(report) == [MatchChange.RELEASE]


def test_a_repeated_app_vouch_writes_nothing(
    held: tuple[Match, Match, MatchFlag], trusted: PartnerApplication
) -> None:
    vouch_for_match(held[0], actor=trusted)
    before = _written()

    vouch_for_match(held[0], actor=trusted)

    assert _written() == before
    assert MatchVouch.objects.count() == 1


def test_the_players_may_still_vouch_for_it(
    held: tuple[Match, Match, MatchFlag], players: list[Player]
) -> None:
    match, report, flag = held
    for made in (match, report):
        vouch_for_match(made, actor=players[0].account)
        vouch_for_match(made, actor=players[2].account)

    flag.refresh_from_db()
    assert flag.resolution == FlagResolution.APPROVED


def test_no_player_is_asked_for_a_vouch_the_app_gave(
    held: tuple[Match, Match, MatchFlag],
    trusted: PartnerApplication,
    players: list[Player],
) -> None:
    match, report, flag = held
    asked = {match.pk, report.pk}

    def needs_vouch(player: Player) -> set[int]:
        listed = my_matches(player, [MyMatchState.NEEDS_YOU])
        return set(listed.values_list("pk", flat=True))

    for player in players:
        assert needs_vouch(player) == asked

    vouch_for_match(match, actor=trusted)

    for player, team in zip(players, "AABB", strict=True):
        assert player.account is not None
        assert needs_vouch(player) == {report.pk}
        assert matches_vouched_at_own_level([match, report], player.account) == {
            match.pk
        }
        assert notices._side_vouched(flag, match, team)
        assert not notices._side_vouched(flag, report, team)


def test_an_app_vouch_never_covers_the_other_match(
    held: tuple[Match, Match, MatchFlag],
    trusted: PartnerApplication,
) -> None:
    match, report, flag = held

    with pytest.raises(MatchActionDenied):
        vouch_for_match(report, actor=trusted)
    vouch_for_match(match, actor=trusted)

    flag.refresh_from_db()
    assert flag.resolved_at is None


def test_the_app_vouches_for_both_its_own_matches(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    first = _send(trusted, players)
    second = _send(trusted, players, games=OTHER_GAMES)

    vouch_for_match(first, actor=trusted)
    vouch_for_match(second, actor=trusted)

    assert first.is_counted()
    assert second.is_counted()


def _refuses_a_vouch(
    application: PartnerApplication, match: Match, error: type[Exception]
) -> None:
    before = _written()
    assert vouch_level(application, match) is None
    with pytest.raises(error):
        vouch_for_match(match, actor=application)
    assert _written() == before
    assert not MatchVouch.objects.exists()


def test_in_its_trial_the_app_vouches_for_nothing(
    held: tuple[Match, Match, MatchFlag],
    trusted: PartnerApplication,
    in_trial: PartnerApplication,
    players: list[Player],
) -> None:
    match, report, _hold = held
    trial_match = _send(in_trial, players, games=((11, 4), (11, 5)))
    _new_trial(trusted)

    _refuses_a_vouch(trusted, match, MatchActionDenied)
    _refuses_a_vouch(trusted, report, MatchActionDenied)
    _refuses_a_vouch(in_trial, trial_match, MatchActionDenied)


def test_after_its_trial_the_app_vouches_for_no_trial_match(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    _counted_report(players, games=OTHER_GAMES)
    match = _send(in_trial, players)
    _confirm(match, players[0], players[2])
    end_direct_trial_for_test(in_trial)

    _refuses_a_vouch(in_trial, match, MatchActionDenied)


def test_the_app_vouches_for_no_match_of_anothers_or_with_a_club(
    held: tuple[Match, Match, MatchFlag], trusted: PartnerApplication
) -> None:
    other = direct_application(trial=False)
    with_club = MatchFactory.create(
        direct=True, submitted_by_application=trusted, club=ClubFactory.create()
    )

    _refuses_a_vouch(other, held[0], MatchActionDenied)
    _refuses_a_vouch(trusted, with_club, MatchActionDenied)


def test_without_its_approval_the_app_vouches_for_nothing(
    held: tuple[Match, Match, MatchFlag], trusted: PartnerApplication
) -> None:
    _withdraw(trusted)

    _refuses_a_vouch(trusted, held[0], MatchActionDenied)


def test_a_vouch_outlives_the_apps_approval(
    held: tuple[Match, Match, MatchFlag],
    trusted: PartnerApplication,
    players: list[Player],
) -> None:
    """As a confirmation row does (ADR 0034)."""
    match, report, flag = held
    vouch_for_match(match, actor=trusted)
    _withdraw(trusted)

    vouch_for_match(report, actor=players[1].account)
    vouch_for_match(report, actor=players[2].account)

    flag.refresh_from_db()
    assert flag.resolution == FlagResolution.APPROVED


# How disputes and holds end with no moderator (criterion 9).


def _days_on(days: int) -> datetime:
    return timezone.now() + timedelta(days=days)


def test_a_dispute_nobody_ends_expires_and_a_resend_waits(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)

    assert expire_disputes_and_holds(now=_days_on(31)) == 1

    assert _status(match) == MatchStatus.VOIDED
    _waits(_send(trusted, players))


def test_a_hold_behind_a_confirmed_match_ends_at_the_period(
    held: tuple[Match, Match, MatchFlag],
) -> None:
    match, report, _hold = held

    assert expire_disputes_and_holds(now=_days_on(31)) == 1

    assert _status(match) == MatchStatus.VOIDED
    assert Match.objects.get(pk=report.pk).is_counted()


@override_settings(MATCH_CONFIRMATION_EXPIRY_DAYS=10)
def test_a_hold_behind_a_pending_match_ends_once_that_expires(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players, games=OTHER_GAMES)
    match = _send(trusted, players)
    assert not match.is_counted()

    assert expire_unconfirmed_matches(now=_days_on(11)) == 1

    assert _status(report) == MatchStatus.VOIDED
    assert Match.objects.get(pk=match.pk).is_counted()


@override_settings(MATCH_CONFIRMATION_EXPIRY_DAYS=10)
def test_a_trial_match_that_expired_sent_again_is_pending(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _after_trial(in_trial, players)

    assert expire_unconfirmed_matches(now=_days_on(11)) == 1

    assert _status(match) == MatchStatus.VOIDED
    _waits(_send(in_trial, players))


# A revocation (criterion 11, #559).


def test_a_revocation_voids_the_repeats_and_corrections_still_waiting(
    in_trial: PartnerApplication,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    void_match(_after_trial(in_trial, players), actor=in_trial)
    repeat = _send(in_trial, players)
    others = [PlayerFactory.create() for _ in range(4)]
    corrected = edit_match(
        _disputed(in_trial, others),
        actor=in_trial,
        reason=REASON,
        **_content(others, games=OTHER_GAMES),
    )
    counted = _send(in_trial, [PlayerFactory.create() for _ in range(4)])
    for match in (repeat, corrected):
        assert _status(match) == MatchStatus.PENDING

    with django_capture_on_commit_callbacks(execute=True):
        assert revoke_application(in_trial, actor=reviewer(), reason=REASON)

    for match in (repeat, corrected):
        assert _status(match) == MatchStatus.VOIDED
        player = match.participants.all()[0].player
        with pytest.raises(MatchStateError):
            confirm_match(match, actor=player.account)
    assert _status(counted) == MatchStatus.CONFIRMED


# The hold notice says who can vouch.

NEEDS_BOTH = "One player from each team needs to vouch."
APP_CAN_TOO = (
    "One player from each team needs to vouch, unless the app that sent the "
    "match vouches for it."
)


def _hold_notice(match: Match, player: Player) -> list[str]:
    message = emails.render_hold_notice(
        player.account, match, team="A", ends_on=WORKFLOW_PLAYED_ON
    )
    [(html, _mimetype)] = message.alternatives
    return [str(message.body), str(html)]


def test_the_hold_notice_says_the_app_can_vouch(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    for body in _hold_notice(_send(trusted, players), players[0]):
        assert APP_CAN_TOO in body
        assert NEEDS_BOTH not in body
        assert trusted.name not in body


def test_the_hold_notice_leaves_other_matches_to_their_players(
    in_trial: PartnerApplication, trusted: PartnerApplication, players: list[Player]
) -> None:
    with_club = MatchFactory.create(
        direct=True, submitted_by_application=trusted, club=ClubFactory.create()
    )
    for match in (
        _send(in_trial, players),
        _report(players, games=OTHER_GAMES),
        with_club,
    ):
        for body in _hold_notice(match, players[0]):
            assert NEEDS_BOTH in body
            assert "unless the app" not in body


def test_only_the_recorded_section_asks_who_recorded_a_match(
    players: list[Player],
) -> None:
    report = _report(players)
    line = emails.DigestLine(match=report, team="A", ends_on=None)

    with mock.patch.object(emails, "_is_direct", return_value=False) as asked:
        emails.render_notice_digest(
            players[0].account, {"match_confirmation_requested": [line]}
        )
        asked.assert_not_called()
        emails.render_notice_digest(players[0].account, {"match_recorded": [line]})

    asked.assert_called_once_with(report)
