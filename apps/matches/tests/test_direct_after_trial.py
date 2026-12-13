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
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import services
from apps.matches.models import Match, MatchFlag, MatchFormat, MatchStatus, MatchType
from apps.matches.permissions import (
    MatchActionDenied,
    in_direct_trial,
    settles_direct_dispute,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    end_direct_trial_for_test,
)
from apps.matches.workflow import (
    MatchStateError,
    ReasonRefused,
    ReasonRequired,
    confirm_match,
    dispute_match,
    edit_match,
    resolve_dispute,
    void_match,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import Player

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
