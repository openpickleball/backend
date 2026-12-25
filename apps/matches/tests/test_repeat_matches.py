"""Which submissions are another match, and which repeat one (#712, ADR
0148). Made-up data only.

The rules for each sender, through ``record_match``. The order two senders'
matches arrive in is in ``test_repeat_interleavings.py``, and submissions at
the same time in ``test_repeat_race.py``.
"""

from typing import Any

import pytest

from apps.audit.models import AuditAction, AuditEvent
from apps.events.models import Event
from apps.matches.models import Match, MatchFlag, MatchStatus
from apps.matches.repeats import RepeatHint
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    MatchValidationError,
    record_match,
)
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import (
    confirmed_by_duplicate,
    direct_application,
    void_for_test,
)
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    Games,
    ResultsSheet,
    an_event,
    confirm_report,
    counted,
    direct_sender,
    event_sender,
    four_players,
    live,
    member_of,
    open_holds,
    report,
)
from apps.matches.workflow import dispute_match, resolve_dispute
from apps.players.models import Player

pytestmark = pytest.mark.django_db


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


@pytest.fixture(params=["direct", "event"])
def app(request: pytest.FixtureRequest, event: Event) -> AppSender:
    return direct_sender() if request.param == "direct" else event_sender(event)


def _refused(send: Any) -> DuplicateMatchError:
    before = live()
    with pytest.raises(DuplicateMatchError) as error:
        send()
    assert live() == before
    return error.value


def _sheet(
    event: Event, *rows: tuple[Games, int | None], member: Any = None
) -> ResultsSheet:
    return ResultsSheet(event, member or member_of(event), rows)


# One application.


@pytest.mark.parametrize("games", [S1, S2])
def test_an_app_sends_two_matches_with_two_ids(
    app: AppSender, players: list[Player], games: Games, signals: SignalLog
) -> None:
    first = app.send(players, S1, "pool-1")
    second = app.send(players, games, "medal-1")

    assert (first.repeat, second.repeat) == (0, 1 if games == S1 else 0)
    assert counted() == 2
    assert open_holds() == 0
    assert signals.confirmed == [first.pk, second.pk]
    assert signals.changed == []


def test_the_same_id_again_is_refused(app: AppSender, players: list[Player]) -> None:
    first = app.send(players, S1, "pool-1")
    second = app.send(players, S1, "medal-1")

    for match, external_id in ((first, "pool-1"), (second, "medal-1")):
        error = _refused(
            lambda external_id=external_id: app.send(players, S1, external_id)
        )
        assert error.kind == DuplicateKind.DUPLICATE_EXTERNAL_ID
        assert error.existing_code == match.public_code


def test_a_match_with_no_id_is_never_another_match(
    event: Event, players: list[Player]
) -> None:
    """Only the API requires an id: the service's own callers may not send
    one, and then nothing says the two are two."""
    app = event_sender(event)
    app.send(players, S1, "pool-1")

    _refused(
        lambda: record_match(
            format="doubles",
            team_a=players[:2],
            team_b=players[2:],
            games=S1,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_application=app.application,
            event=event,
        )
    )


@pytest.mark.parametrize("games", [S1, S2])
def test_a_disputed_match_is_not_sent_around(
    event: Event, players: list[Player], games: Games
) -> None:
    """Its own match is disputed: a copy under a new id is refused, and a
    near copy is held until the dispute ends."""
    app = event_sender(event)
    first = app.send(players, S1)
    dispute_match(first, actor=players[2].account)

    if games == S1:
        _refused(lambda: app.send(players, games))
    else:
        second = app.send(players, games)
        assert not second.is_counted()
        resolve_dispute(
            first, actor=app.application, outcome="voided", reason="Made-up reason."
        )
        assert second.is_counted()


def test_an_app_in_its_trial_records_two_trial_matches(players: list[Player]) -> None:
    app = AppSender(direct_application())
    first, second = app.send(players), app.send(players)

    assert (first.status, second.status) == (MatchStatus.PENDING,) * 2
    assert open_holds() == 0


# Two trusted senders.


def test_two_senders_same_scores_are_one_match(
    app: AppSender, players: list[Player]
) -> None:
    app.send(players)

    error = _refused(lambda: direct_sender().send(players))

    assert error.kind == DuplicateKind.DUPLICATE_MATCH
    assert error.existing_code is None


def test_two_senders_other_scores_are_held(
    app: AppSender, players: list[Player], signals: SignalLog
) -> None:
    first = app.send(players, S1)
    direct_sender().send(players, S2)

    assert counted() == 0
    assert open_holds() == 1
    assert signals.changes(first) == [MatchChange.HOLD]


# An Organizer's results file.


def test_a_file_with_a_pool_and_a_medal_match(
    event: Event, players: list[Player]
) -> None:
    sheet = _sheet(event, (S1, None), (S2, None))

    assert None not in sheet.send_all(players)
    assert counted() == 2
    assert open_holds() == 0


def test_two_rows_with_the_same_scores_need_numbers(
    event: Event, players: list[Player]
) -> None:
    sheet = _sheet(event, (S1, None), (S1, None))
    sheet.send(players, 0)

    error = _refused(lambda: sheet.send(players, 1))

    assert error.hint == RepeatHint.ADD_NUMBERS
    numbered = _sheet(event, (S1, 1), (S1, 2), member=sheet.member)
    assert [match is None for match in numbered.send_all(players)] == [True, False]
    assert counted() == 2


def test_numbered_rows_with_the_same_scores_both_count(
    event: Event, players: list[Player]
) -> None:
    sheet = _sheet(event, (S1, 1), (S1, 2))

    first, second = sheet.send_all(players)

    assert first is not None
    assert second is not None
    assert [(m.match_number, m.repeat) for m in (first, second)] == [(1, 0), (2, 1)]
    assert counted() == 2


@pytest.mark.parametrize(
    "rows",
    [
        ((S1, None), (S2, None)),
        ((S1, 1), (S1, 2)),
        ((S1, 1), (S1, 2), (S2, 3)),
        ((S1, 1), (S2, None)),
    ],
)
@pytest.mark.parametrize("other_member", [True, False])
def test_the_same_file_again_records_nothing(
    event: Event,
    players: list[Player],
    rows: tuple[tuple[Games, int | None], ...],
    other_member: bool,
) -> None:
    sheet = _sheet(event, *rows)
    sheet.send_all(players)

    again = _sheet(event, *rows, member=None if other_member else sheet.member)

    assert again.send_all(players) == [None] * len(rows)
    assert counted() == len(rows)
    assert open_holds() == 0


def test_a_renumbered_file_records_nothing(event: Event, players: list[Player]) -> None:
    _sheet(event, (S1, 1), (S1, 2)).send_all(players)

    sheet = _sheet(event, (S1, 8), (S1, 9))

    assert _refused(lambda: sheet.send(players, 0)).hint == RepeatHint.LIST_ALL
    assert sheet.send_all(players) == [None, None]


def test_a_second_file_must_list_both(event: Event, players: list[Player]) -> None:
    _sheet(event, (S1, 1)).send_all(players)

    error = _refused(lambda: _sheet(event, (S1, 2)).send(players, 0))

    assert error.hint == RepeatHint.LIST_ALL
    both = _sheet(event, (S1, 1), (S1, 2))
    assert [match is None for match in both.send_all(players)] == [True, False]
    assert counted() == 2


def test_a_corrected_row_with_its_number_is_refused(
    event: Event, players: list[Player]
) -> None:
    _sheet(event, (S1, 1), (S2, 2)).send_all(players)

    sheet = _sheet(event, (S3, 1), (S2, 2))

    assert _refused(lambda: sheet.send(players, 0)).hint == RepeatHint.NUMBER_USED
    assert _refused(lambda: sheet.send(players, 1)).hint is None
    assert counted() == 2


def test_a_corrected_row_without_a_number_is_held(
    event: Event, players: list[Player]
) -> None:
    first, second = _sheet(event, (S1, None), (S2, None)).send_all(players)
    assert first is not None
    assert second is not None

    corrected, _ = _sheet(event, (S3, None), (S2, None)).send_all(players)

    assert corrected is not None
    flag = MatchFlag.objects.get(resolved_at=None, reason="possible_duplicate")
    assert (flag.match, flag.duplicate_of) == (corrected, first)
    assert set(Match.objects.counted()) == {second}


def test_a_member_does_not_go_around_a_dispute_on_their_own_match(
    event: Event, players: list[Player]
) -> None:
    member = member_of(event, players[0].account)
    first = _sheet(event, (S1, 1), member=member).send(players, 0)
    dispute_match(first, actor=players[2].account)

    sheet = _sheet(event, (S1, 1), (S1, 2), (S2, 3), member=member)

    assert sheet.send_all(players)[:2] == [None, None]
    assert counted() == 0


def test_a_file_lists_another_senders_match_once(
    event: Event, players: list[Player]
) -> None:
    """The file has the app's match and one more, so nothing is held."""
    direct_sender().send(players, S1)

    sheet = _sheet(event, (S1, None), (S2, None)).send_all(players)

    assert [match is None for match in sheet] == [True, False]
    assert counted() == 2
    assert open_holds() == 0


def test_one_row_does_not_speak_for_two_matches(
    event: Event, players: list[Player]
) -> None:
    """The app sent two matches with the same scores and the file lists
    one, so the file's other match stays held: three never count when
    nobody reported three."""
    app = direct_sender()
    app.send(players, S1)
    app.send(players, S1)

    _sheet(event, (S1, None), (S2, None)).send_all(players)

    assert counted() <= 2


def test_a_file_in_the_organizers_trial_clears_no_other_senders_match(
    players: list[Player],
) -> None:
    trial = an_event(trial=True)
    earlier = direct_sender().send(players, S1)

    _sheet(trial, (S1, None), (S2, None)).send_all(players)

    assert not earlier.is_counted()


def test_numbers_are_the_events_own(event: Event, players: list[Player]) -> None:
    """Another Event's number 1 says nothing about this one's."""
    _sheet(an_event(), (S1, 1)).send_all(players)

    sheet = _sheet(event, (S1, 1), (S1, 2))

    assert [match is None for match in sheet.send_all(players)] == [True, False]
    assert counted() == 2


def test_only_an_organizer_gives_a_number(players: list[Player]) -> None:
    with pytest.raises(MatchValidationError) as error:
        record_match(
            format="doubles",
            team_a=players[:2],
            team_b=players[2:],
            games=S1,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=players[0].account,
            match_number=1,
        )
    assert [issue.field for issue in error.value.issues] == ["match_number"]


# Players.


def test_a_player_reports_a_second_match(
    players: list[Player], signals: SignalLog
) -> None:
    first = report(players)

    second = report(players, separate_from=[first.public_code])

    assert (first.another_match, second.another_match) == (False, True)
    assert (second.repeat, open_holds()) == (1, 0)
    assert counted() == 0
    confirm_report(second, players)
    confirm_report(first, players)
    assert counted() == 2


def test_a_second_report_with_other_scores_is_not_held(players: list[Player]) -> None:
    first = report(players)
    second = report(players, S2, separate_from=[first.public_code])

    assert second.another_match
    assert open_holds() == 0


@pytest.mark.parametrize("by", [0, 1, 2])
def test_the_same_scores_are_refused_without_the_players_word(
    players: list[Player], by: int
) -> None:
    first = report(players)

    error = _refused(lambda: report(players, by=by))

    assert error.existing_code == first.public_code


def test_the_same_second_report_again_is_refused(players: list[Player]) -> None:
    first = report(players)
    second = report(players, separate_from=[first.public_code])

    error = _refused(lambda: report(players, separate_from=[first.public_code]))

    assert error.existing_code == second.public_code
    both = [first.public_code, second.public_code]
    assert report(players, separate_from=both).repeat == 2


def test_a_player_names_only_players_reports(
    app: AppSender, players: list[Player]
) -> None:
    """A trusted match is never set aside on a player's word."""
    trusted = app.send(players)

    _refused(lambda: report(players, separate_from=[trusted.public_code]))
    near = report(players, S2, separate_from=[trusted.public_code])

    assert not near.another_match
    assert open_holds() == 1


def test_a_code_that_does_not_fit_has_no_effect(players: list[Player]) -> None:
    first = report(players)
    elsewhere = report(four_players())
    codes = ["", "M-0000-0000-0000", "made up", elsewhere.public_code]

    _refused(lambda: report(players, separate_from=codes))
    near = report(players, S2, separate_from=codes)

    assert not near.another_match
    assert MatchFlag.objects.get(match=near).duplicate_of == first


# A player's report and a trusted match.


def _senders(event: Event) -> dict[str, Any]:
    batched = event_sender(event)
    return {
        "app": lambda players, games: direct_sender().send(players, games),
        "event_app": lambda players, games: batched.send(players, games),
        "file": lambda players, games: _sheet(event, (games, None)).send(players, 0),
    }


@pytest.mark.parametrize("sender", ["app", "event_app", "file"])
@pytest.mark.parametrize("games", [S1, S2])
def test_an_unconfirmed_report_does_not_stop_a_trusted_match(
    event: Event, players: list[Player], sender: str, games: Games, signals: SignalLog
) -> None:
    reported = report(players, S1)

    trusted = _senders(event)[sender](players, games)

    assert set(Match.objects.counted()) == {trusted}
    reported.refresh_from_db()
    assert reported.status == MatchStatus.PENDING
    assert trusted.repeat == (1 if games == S1 else 0)
    confirm_report(reported, players)
    # The same scores: one match told twice, and the trusted one counts.
    # Other scores: nobody can tell, so both are held.
    assert set(Match.objects.counted()) == ({trusted} if games == S1 else set())


def test_a_file_lists_a_players_report_too(event: Event, players: list[Player]) -> None:
    """The report is the file's first match, so it never holds the second,
    confirmed or not."""
    reported = report(players, S1)

    first, second = _sheet(event, (S1, None), (S2, None)).send_all(players)
    confirm_report(reported, players)

    assert set(Match.objects.counted()) == {first, second}


@pytest.mark.parametrize("sender", ["event_app", "file"])
def test_a_disputed_report_does_not_stop_an_organizers_match(
    event: Event, players: list[Player], sender: str
) -> None:
    dispute_match(report(players), actor=players[2].account)

    trusted = _senders(event)[sender](players, S1)

    assert set(Match.objects.counted()) == {trusted}


def test_a_direct_match_leaves_a_disputed_report_to_its_players(
    players: list[Player],
) -> None:
    """#558: the app never settles a dispute with the same scores."""
    dispute_match(report(players), actor=players[2].account)

    _refused(lambda: direct_sender().send(players))


def test_a_member_never_settles_their_own_report(
    event: Event, players: list[Player]
) -> None:
    """#596: the member plays in the report, so it rests on the players."""
    report(players)
    member = member_of(event, players[2].account)

    _refused(lambda: _sheet(event, (S1, None), member=member).send(players, 0))


def test_a_confirmed_report_refuses_the_same_scores(
    app: AppSender, players: list[Player]
) -> None:
    confirm_report(report(players), players)

    _refused(lambda: app.send(players))


def test_a_trial_match_does_not_set_a_report_aside(players: list[Player]) -> None:
    report(players)

    _refused(lambda: AppSender(direct_application()).send(players))
    _refused(lambda: _sheet(an_event(trial=True), (S1, None)).send(players, 0))


def test_two_reports_and_a_file_with_both(event: Event, players: list[Player]) -> None:
    first = report(players)
    second = report(players, separate_from=[first.public_code])

    _sheet(event, (S1, 1), (S1, 2)).send_all(players)
    confirm_report(first, players)
    confirm_report(second, players)

    assert counted() == 2


@pytest.mark.parametrize("confirmed", [1, 2])
def test_confirmed_reports_take_their_place_in_a_file(
    event: Event, players: list[Player], confirmed: int
) -> None:
    first = report(players)
    second = report(players, separate_from=[first.public_code])
    for match in (first, second)[:confirmed]:
        confirm_report(match, players)

    _sheet(event, (S1, 1), (S1, 2)).send_all(players)

    assert counted() == 2


def test_a_member_confirms_a_report_with_one_match(
    event: Event, players: list[Player]
) -> None:
    """An Organizer's single match has no id and no number, so it confirms
    the report, as before."""
    reported = report(players)
    member = member_of(event)
    values: dict[str, Any] = {
        "format": "doubles",
        "team_a": players[:2],
        "team_b": players[2:],
        "games": S1,
        "played_on": WORKFLOW_PLAYED_ON,
        "submitted_by_user": member,
        "event": event,
    }

    for _ in range(2):
        recorded = record_match(**values)
        assert (recorded.match, recorded.created) == (reported, False)

    assert set(Match.objects.counted()) == {reported}


def test_a_match_an_app_confirmed_before_stays_its_answer(
    event: Event, players: list[Player]
) -> None:
    """An app's duplicate confirmed a report before #712. Its retry gets
    the same answer."""
    reported = report(players)
    app = event_sender(event)
    confirmed_by_duplicate(reported, app.application)

    assert app.send(players) == reported
    assert live() == 1


def test_a_voided_match_is_no_match(app: AppSender, players: list[Player]) -> None:
    void_for_test(app.send(players))

    assert direct_sender().send(players).repeat == 0


def test_the_events_of_a_second_match(app: AppSender, players: list[Player]) -> None:
    app.send(players)
    second = app.send(players)

    events = AuditEvent.objects.filter(target_object_id=str(second.pk)).values_list(
        "action", flat=True
    )
    assert AuditAction.MATCH_CONFIRM in events
