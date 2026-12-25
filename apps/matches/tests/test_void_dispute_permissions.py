"""Which void a player may dispute, until when, and who settles it (#586,
ADR 0131). Made-up data only."""

from datetime import UTC, date, datetime

import pytest

from apps.accounts.models import User
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.events.models import Event
from apps.matches.models import Match, MatchStatus, MatchType, SubmissionBatch
from apps.matches.permissions import (
    VOID_DISPUTE_WINDOW_DAYS,
    organizer_voided_at,
    settled_own_dispute,
    settles_void_dispute,
    void_disputable_until,
)
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    end_direct_trial_for_test,
    raw_update,
)
from apps.matches.tests.void_dispute_builders import (
    REASON,
    back_to_trial,
    event_match,
    events_of,
    member_of,
    organizer_void,
    unverify,
)
from apps.matches.workflow import dispute_match, void_match, void_submission_batch
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def voided(event: Event, players: list[Player], member: User) -> Match:
    return organizer_void(event_match(event, players, member), member)


def test_an_organizer_s_void_gives_its_time(voided: Match) -> None:
    [event] = events_of(voided, AuditAction.MATCH_VOID)

    assert organizer_voided_at(voided) == event.created_at


def test_a_void_with_no_rule_gives_none(
    event: Event, players: list[Player], member: User
) -> None:
    # As every void from before this rule, which the log cannot change.
    match = void_match(event_match(event, players, member), actor=member)

    assert organizer_voided_at(match) is None


def test_a_bulk_void_gives_none(
    event: Event, players: list[Player], member: User, moderator: User
) -> None:
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    match = event_match(event, players, member, submission_batch=batch)
    void_submission_batch(batch, actor=moderator, reason=REASON)

    assert organizer_voided_at(match) is None


def test_a_partner_s_void_gives_none(players: list[Player]) -> None:
    application = direct_application()
    match = event_match(
        None,  # type: ignore[arg-type]
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=application,
        match_type=MatchType.TOURNAMENT,
    )
    end_direct_trial_for_test(application)
    void_match(match, actor=application)

    assert organizer_voided_at(match) is None


def test_a_void_that_settled_a_dispute_gives_none(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    dispute_match(match, actor=players[0].account)

    organizer_void(match, member)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    assert organizer_voided_at(match) is None


def test_a_corrected_void_gives_none(voided: Match) -> None:
    MatchFactory.create(corrects=voided)

    assert organizer_voided_at(voided) is None


def test_a_match_that_is_not_voided_gives_none(voided: Match) -> None:
    raw_update(voided, status=MatchStatus.CONFIRMED)

    assert organizer_voided_at(voided) is None


def test_the_window_is_30_days_by_utc_date() -> None:
    assert VOID_DISPUTE_WINDOW_DAYS == 30
    # 01:30 on June 2 in UTC+3 is still June 1 in UTC.
    late = datetime.fromisoformat("2026-06-02T01:30:00+03:00")
    assert void_disputable_until(late) == date(2026, 7, 1)
    assert void_disputable_until(datetime(2026, 6, 1, tzinfo=UTC)) == date(2026, 7, 1)


def test_the_member_who_voided_settles(voided: Match, member: User) -> None:
    assert settles_void_dispute(member, voided)


def test_another_member_settles(event: Event, voided: Match) -> None:
    assert settles_void_dispute(member_of(event), voided)


def test_a_member_who_played_never_settles(
    event: Event, voided: Match, players: list[Player]
) -> None:
    assert not settles_void_dispute(member_of(event, players[2].account), voided)


def test_a_member_who_would_play_in_the_correction_never_settles_by_it(
    event: Event, voided: Match
) -> None:
    newcomer = PlayerFactory.create()
    account = member_of(event, newcomer.account)

    assert settles_void_dispute(account, voided)
    assert not settles_void_dispute(account, voided, new_player_ids=[newcomer.pk])


@pytest.mark.parametrize("flaw", ["no_mfa", "held", "outsider", "inactive"])
def test_an_account_without_organizer_authority_never_settles(
    event: Event, voided: Match, flaw: str
) -> None:
    if flaw == "no_mfa":
        account = member_of(event, mfa=False)
    elif flaw == "held":
        account = member_of(event, hold_ends_at=datetime(2999, 1, 1, tzinfo=UTC))
    elif flaw == "inactive":
        account = member_of(event)
        User.objects.filter(pk=account.pk).update(is_active=False)
    else:
        account = PlayerFactory.create().account

    assert not settles_void_dispute(account, voided)


def test_no_one_settles_for_an_unverified_organizer(
    event: Event, voided: Match, member: User
) -> None:
    unverify(event.organizer)

    assert not settles_void_dispute(member, voided)


def test_no_one_settles_for_an_organizer_in_its_trial(
    event: Event, voided: Match, member: User
) -> None:
    back_to_trial(event.organizer)

    assert not settles_void_dispute(member, voided)


def test_a_trial_match_is_never_settled(voided: Match, member: User) -> None:
    raw_update(voided, organizer_trial=True)

    assert not settles_void_dispute(member, voided)


def test_an_application_never_settles(
    event: Event, players: list[Player], member: User
) -> None:
    application: PartnerApplication = approved_application(organizer=event.organizer)
    match = event_match(
        event,
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=application,
    )
    organizer_void(match, member)

    assert settles_void_dispute(member, match)
    assert not settles_void_dispute(application, match)


def test_a_moderator_never_settles(voided: Match, moderator: User) -> None:
    assert not settles_void_dispute(moderator, voided)


@pytest.mark.parametrize(
    ("action", "settled"),
    [
        (AuditAction.MATCH_VOID_DISPUTE_OUTCOME, True),
        (AuditAction.MATCH_VOID_DISPUTE, False),
        (AuditAction.MATCH_VOID_DISPUTE_WITHDRAW, False),
        (AuditAction.MATCH_VOID_DISPUTE_EXPIRE, False),
    ],
)
def test_only_an_outcome_settles_for_the_players_of_the_chain(
    voided: Match,
    players: list[Player],
    member: User,
    action: AuditAction,
    settled: bool,
) -> None:
    correction: Match = MatchFactory.create(corrects=voided)
    record_event(action=action, target=voided, actor=member)

    assert settled_own_dispute(players[0].account, correction) is settled
    assert not settled_own_dispute(member, correction)
