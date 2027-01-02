"""A match played more than 30 days ago is refused (#594, ADR 0133).

The rule is on the date played, for every submitter and every path that
records a new match: a player's report, an Organizer's added match, a CSV
row, and a partner's single and bulk match, with and without an Event. A
CSV row is judged by the UTC day its file was uploaded. A correction may
keep the stored date, or change it to one that was in time when the match
at the start of its correction chain was recorded.

These tests run with the real rule (the ``match_age_limit`` marker), and
with ``timezone.now`` pinned to noon UTC, so none depends on the live
clock crossing midnight. Made-up data only.
"""

import itertools
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import services, tasks
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.results_files import process_results_file
from apps.matches.services import (
    MatchIssue,
    MatchValidationError,
    earliest_played_on,
    record_match,
    validate_match,
)
from apps.matches.tests.factories import direct_application
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.tests.test_organizer_event_matches import signed_in
from apps.matches.tests.test_partner_direct_matches import BULK, CHECK, MATCHES
from apps.matches.tests.test_partner_direct_matches import _patch as partner_patch
from apps.matches.tests.test_partner_direct_matches import _post as partner_post
from apps.matches.tests.void_dispute_builders import member_of, organizer_void
from apps.matches.workflow import (
    correct_voided_match,
    dispute_match,
    dispute_void,
    edit_match,
    restore_voided_match,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

# The real day the tests run, so dates the rest of the code compares with
# the live clock (the Organizer change window) agree with it.
TODAY = datetime.now(UTC).date()
MESSAGE = "A match must be sent to OPEN within 30 days of the date it was played."
TOO_OLD = MatchIssue("played_on", "too_old", MESSAGE)
REASON = "Made-up reason for a test."
GAMES = ((11, 7),)
FIXED_GAMES = ((11, 3),)
_counter = itertools.count(1)


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


type Clock = Callable[[int], None]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Set the clock to noon UTC, a number of days ago."""

    def set_to(days_ago: int) -> None:
        now = datetime.combine(ago(days_ago), time(12), tzinfo=UTC)
        monkeypatch.setattr(timezone, "now", lambda: now)

    return set_to


@pytest.fixture(autouse=True)
def _today(clock: Clock) -> None:
    clock(0)


@pytest.fixture
def event() -> Event:
    """An Event whose dates cover every day these tests use."""
    made: Event = EventFactory.create(
        organizer=verified_organizer(), start_date=ago(400), end_date=TODAY
    )
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


# validate_match: plain input, no database.


def _validate(**overrides: Any) -> object:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "team_a": ("player-a1",),
        "team_b": ("player-b1",),
        "games": GAMES,
        "played_on": ago(30),
        "earliest": ago(30),
    }
    values.update(overrides)
    return validate_match(**values)


def test_the_earliest_date_is_30_days_before_the_day_received() -> None:
    assert earliest_played_on(date(2026, 3, 31)) == date(2026, 3, 1)


def test_the_earliest_date_is_accepted() -> None:
    _validate()


def test_a_date_before_the_earliest_is_one_fixed_issue() -> None:
    with pytest.raises(MatchValidationError) as caught:
        _validate(played_on=ago(31))

    assert list(caught.value.issues) == [TOO_OLD]


def test_a_date_too_old_and_outside_the_event_gets_one_issue() -> None:
    with pytest.raises(MatchValidationError) as caught:
        _validate(played_on=ago(31), event_dates=(ago(5), TODAY))

    assert list(caught.value.issues) == [TOO_OLD]


def test_the_issue_is_listed_with_the_others() -> None:
    with pytest.raises(MatchValidationError) as caught:
        _validate(played_on=ago(31), games=((11, 11),))

    assert [issue.code for issue in caught.value.issues] == ["tie", "too_old"]


def test_no_earliest_date_checks_no_age() -> None:
    _validate(played_on=ago(4000), earliest=None)


# New matches, on every path. Each function sends one match played on the
# given day and returns the issues it got: (field, code, message).

type Issues = list[tuple[str, str, str]]
type Send = Callable[[Event, list[Player], date], Issues]


def _issues(error: dict[str, Any]) -> Issues:
    return [(e["field"], e["code"], e["message"]) for e in error["errors"]]


def _own_body(players: list[Player], played_on: date) -> dict[str, Any]:
    return {
        "format": "singles",
        "played_on": played_on.isoformat(),
        "team_a": [players[0].public_code],
        "team_b": [players[1].public_code],
        "games": [{"team_a": 11, "team_b": 7}],
    }


def _answer(response: Any) -> Issues:
    if response.status_code == 422:
        return _issues(response.json())
    assert response.status_code == 201, response.content
    return []


def _player_report(event: Event, players: list[Player], played_on: date) -> Issues:
    client = Client()
    client.force_login(players[0].account)
    return _answer(
        client.post(
            "/api/v1/matches/",
            _own_body(players, played_on),
            content_type="application/json",
        )
    )


def _organizer_add(event: Event, players: list[Player], played_on: date) -> Issues:
    return _answer(
        signed_in(member_of(event)).post(
            f"/api/v1/organizer/events/{event.public_code}/matches",
            _own_body(players, played_on),
            content_type="application/json",
        )
    )


def _payload(
    players: list[Player], played_on: date, event: Event | None
) -> dict[str, Any]:
    return {
        "external_id": f"made-up-age-{next(_counter)}",
        "played_on": played_on.isoformat(),
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": 7}],
        **({"match_type": "league"} if event is None else {"event": event.public_code}),
    }


def _application(event: Event | None) -> PartnerApplication:
    if event is None:
        return direct_application()
    return approved_application(organizer=event.organizer)


def _single(event: Event | None, players: list[Player], played_on: date) -> Issues:
    body = _payload(players, played_on, event)
    return _answer(partner_post(_application(event), body, MATCHES))


def _many(
    path: str, event: Event | None, players: list[Player], played_on: date
) -> Issues:
    body = {"matches": [_payload(players, played_on, event)]}
    response = partner_post(_application(event), body, path)
    assert response.status_code == 200, response.content
    result = response.json()
    if result["failed"]:
        (failed,) = result["failed"]
        return _issues(failed)
    assert len(result["passed" if path == CHECK else "succeeded"]) == 1
    return []


def _csv_row(players: list[Player], played_on: date) -> list[str]:
    cells = row(players[0], players[1], 7)
    cells[3] = played_on.isoformat()
    return cells


def _csv(event: Event, players: list[Player], played_on: date) -> Issues:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tasks.process_results_file, "delay", lambda *a, **k: None)
        stored = upload(member_of(event), event, [_csv_row(players, played_on)])
    process_results_file(stored.pk)
    stored.refresh_from_db()
    (result,) = stored.report
    return [(",".join(i["columns"]), i["code"], i["message"]) for i in result["issues"]]


# Each path with the field its issue names, and whether it stores a match.
PATHS: dict[str, tuple[Send, str, bool]] = {
    "player_report": (_player_report, "body.played_on", True),
    "organizer_add": (_organizer_add, "body.played_on", True),
    "csv_upload": (_csv, "date", True),
    "partner_event": (_single, "body.played_on", True),
    "partner_direct": (
        lambda event, players, day: _single(None, players, day),
        "body.played_on",
        True,
    ),
    "bulk_event": (
        lambda event, players, day: _many(BULK, event, players, day),
        "body.matches.0.played_on",
        True,
    ),
    "bulk_direct": (
        lambda event, players, day: _many(BULK, None, players, day),
        "body.matches.0.played_on",
        True,
    ),
    "check_event": (
        lambda event, players, day: _many(CHECK, event, players, day),
        "body.matches.0.played_on",
        False,
    ),
    "check_direct": (
        lambda event, players, day: _many(CHECK, None, players, day),
        "body.matches.0.played_on",
        False,
    ),
}


@pytest.mark.parametrize("path", PATHS)
def test_a_match_played_30_days_ago_is_accepted(
    event: Event, players: list[Player], path: str
) -> None:
    send, _field, stores = PATHS[path]

    assert send(event, players, ago(30)) == []
    assert Match.objects.count() == int(stores)


@pytest.mark.parametrize("path", PATHS)
def test_a_match_played_31_days_ago_is_refused(
    event: Event, players: list[Player], path: str
) -> None:
    send, field, _stores = PATHS[path]

    assert send(event, players, ago(31)) == [(field, "too_old", MESSAGE)]
    assert Match.objects.count() == 0


def _record(event: Event | None, players: list[Player], **overrides: Any) -> Match:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "team_a": players[:1],
        "team_b": players[1:],
        "games": GAMES,
        "played_on": ago(31),
        "event": event,
    }
    values.update(overrides)
    if not {"submitted_by_user", "submitted_by_application"} & values.keys():
        values["submitted_by_user"] = (
            players[0].account if event is None else member_of(event)
        )
    return record_match(**values).match


def test_an_event_dated_over_old_days_lets_no_old_match_in(
    event: Event, players: list[Player]
) -> None:
    member = member_of(event)
    # save_event refuses to move an Event here, but an Event gets this old
    # on its own as time passes.
    Event.objects.filter(pk=event.pk).update(start_date=ago(60), end_date=ago(31))
    event.refresh_from_db()

    with pytest.raises(MatchValidationError) as caught:
        _record(event, players, submitted_by_user=member)

    assert list(caught.value.issues) == [TOO_OLD]


def test_a_refused_submitter_still_gets_the_permission_error(
    event: Event, players: list[Player]
) -> None:
    with pytest.raises(MatchPermissionDenied):
        _record(event, players, submitted_by_user=UserFactory.create())


# The CSV upload: the day the file was uploaded, not the day it is read.


def _uploaded(
    event: Event, players: list[Player], clock: Clock, played_on: date
) -> dict[str, Any]:
    """The result of a row uploaded 3 days ago and processed today."""
    clock(3)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tasks.process_results_file, "delay", lambda *a, **k: None)
        stored = upload(member_of(event), event, [_csv_row(players, played_on)])
    clock(0)
    process_results_file(stored.pk)
    stored.refresh_from_db()
    (result,) = stored.report
    return dict(result)


def test_a_row_in_time_when_uploaded_is_recorded_when_processed_later(
    event: Event, players: list[Player], clock: Clock
) -> None:
    result = _uploaded(event, players, clock, ago(33))

    assert result["result"] == "recorded", result
    assert Match.objects.get().played_on == ago(33)


def test_a_row_too_old_when_uploaded_is_refused(
    event: Event, players: list[Player], clock: Clock
) -> None:
    result = _uploaded(event, players, clock, ago(34))

    assert result["result"] == "failed"
    assert [(i["columns"], i["code"]) for i in result["issues"]] == [
        (["date"], "too_old")
    ]
    assert SubmissionBatch.objects.get().matches.count() == 0


# Corrections. Each scene's match was recorded 50 days ago and played 60
# days ago, so a date up to 80 days ago was in time when it was recorded.

RECORDED = 50
PLAYED = 60
OLDEST = RECORDED + 30

type Correct = Callable[[date], Match]


def _content(players: list[Player], played_on: date) -> dict[str, Any]:
    return {
        "format": MatchFormat.SINGLES,
        "team_a": players[:1],
        "team_b": players[1:],
        "games": FIXED_GAMES,
        "played_on": played_on,
    }


def _by_organizer(event: Event, players: list[Player], clock: Clock) -> Correct:
    match = _record(event, players, played_on=ago(PLAYED))
    clock(0)
    actor = member_of(event)
    return lambda day: edit_match(
        match,
        actor=actor,
        reason=REASON,
        as_organizer=True,
        **_content(players, day),
    )


def _by_settling(event: Event, players: list[Player], clock: Clock) -> Correct:
    match = _record(event, players, played_on=ago(PLAYED))
    dispute_match(match, actor=players[1].account)
    clock(0)
    actor = member_of(event)
    return lambda day: edit_match(
        match, actor=actor, reason=REASON, **_content(players, day)
    )


def _by_player(event: Event, players: list[Player], clock: Clock) -> Correct:
    match = _record(None, players, played_on=ago(PLAYED))
    clock(0)
    return lambda day: edit_match(
        match, actor=players[1].account, as_player=True, **_content(players, day)
    )


def _by_partner(event: Event, players: list[Player], clock: Clock) -> Correct:
    application = approved_application(organizer=event.organizer)
    match = _record(
        event,
        players,
        played_on=ago(PLAYED),
        submitted_by_application=application,
    )
    clock(0)
    return lambda day: edit_match(match, actor=application, **_content(players, day))


def _by_direct_partner(event: Event, players: list[Player], clock: Clock) -> Correct:
    application = direct_application(trial=False)
    match = _record(
        None,
        players,
        played_on=ago(PLAYED),
        submitted_by_application=application,
        match_type="league",
    )
    clock(0)
    return lambda day: edit_match(match, actor=application, **_content(players, day))


def _disputed_void(event: Event, players: list[Player], clock: Clock) -> Match:
    match = _record(event, players, played_on=ago(PLAYED))
    clock(0)
    voided = organizer_void(match, member_of(event))
    return dispute_void(voided, actor=players[0].account)


def _after_a_void(event: Event, players: list[Player], clock: Clock) -> Correct:
    voided = _disputed_void(event, players, clock)
    actor = member_of(event)
    return lambda day: correct_voided_match(
        voided, actor=actor, reason=REASON, **_content(players, day)
    )


CORRECTIONS: dict[str, Callable[[Event, list[Player], Clock], Correct]] = {
    "organizer": _by_organizer,
    "settling": _by_settling,
    "player": _by_player,
    "partner": _by_partner,
    "direct_partner": _by_direct_partner,
    "voided": _after_a_void,
}


@pytest.fixture(params=CORRECTIONS)
def correct(
    request: pytest.FixtureRequest,
    event: Event,
    players: list[Player],
    clock: Clock,
) -> Correct:
    clock(RECORDED)
    return CORRECTIONS[request.param](event, players, clock)


@pytest.mark.parametrize("days", [PLAYED, PLAYED - 1, OLDEST, 1])
def test_a_correction_keeps_or_fixes_the_date(correct: Correct, days: int) -> None:
    corrected = correct(ago(days))

    assert corrected.played_on == ago(days)
    assert corrected.status != MatchStatus.VOIDED


def test_a_correction_cannot_carry_a_match_past_the_limit(correct: Correct) -> None:
    before = list(Match.objects.values_list("pk", "status"))

    with pytest.raises(MatchValidationError) as caught:
        correct(ago(OLDEST + 1))

    assert list(caught.value.issues) == [TOO_OLD]
    assert list(Match.objects.values_list("pk", "status")) == before


def test_a_later_correction_is_judged_by_the_first_match_of_its_chain(
    event: Event, players: list[Player], clock: Clock
) -> None:
    clock(RECORDED)
    match = _record(event, players, played_on=ago(PLAYED))
    actor = member_of(event)

    def again(match: Match, days: int, loser: int) -> Match:
        changed = {"games": ((11, loser),)}
        content: dict[str, Any] = _content(players, ago(days)) | changed
        return edit_match(
            match, actor=actor, reason=REASON, as_organizer=True, **content
        )

    # Each step is recorded later than the one before, so a limit counted
    # from the latest match would refuse OLDEST, and one counted from the
    # stored date would let the last step through.
    clock(20)
    second = again(match, 70, 2)
    clock(0)
    third = again(second, OLDEST, 3)

    with pytest.raises(MatchValidationError) as caught:
        again(third, OLDEST + 1, 4)
    assert list(caught.value.issues) == [TOO_OLD]


def test_a_match_recorded_before_the_rule_keeps_its_date_only(
    event: Event, players: list[Player], clock: Clock
) -> None:
    clock(RECORDED)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(services, "MATCH_MAX_AGE_DAYS", 365)
        match = _record(event, players, played_on=ago(200))
    clock(0)
    actor = member_of(event)

    with pytest.raises(MatchValidationError) as caught:
        edit_match(
            match,
            actor=actor,
            reason=REASON,
            as_organizer=True,
            **_content(players, ago(199)),
        )
    assert list(caught.value.issues) == [TOO_OLD]

    kept = edit_match(
        match,
        actor=actor,
        reason=REASON,
        as_organizer=True,
        **_content(players, ago(200)),
    )
    assert kept.played_on == ago(200)


def test_a_voided_match_is_restored_on_its_stored_date(
    event: Event, players: list[Player], clock: Clock
) -> None:
    clock(RECORDED)
    voided = _disputed_void(event, players, clock)

    restored = restore_voided_match(voided, actor=member_of(event), reason=REASON)

    assert restored.played_on == ago(PLAYED)
    assert restored.status == MatchStatus.CONFIRMED


def test_the_partner_correction_names_the_field(
    event: Event, players: list[Player], clock: Clock
) -> None:
    clock(RECORDED)
    application = approved_application(organizer=event.organizer)
    match = _record(
        event, players, played_on=ago(PLAYED), submitted_by_application=application
    )
    clock(0)

    response = partner_patch(
        application,
        match.public_code,
        {
            "played_on": ago(OLDEST + 1).isoformat(),
            "format": "singles",
            "games": [{"team_a": 11, "team_b": 3}],
        },
    )

    assert response.status_code == 422
    assert _issues(response.json()) == [("body.played_on", "too_old", MESSAGE)]


def test_the_message_names_the_limit_and_no_date() -> None:
    for day in (ago(31), TODAY):
        for form in (day.isoformat(), day.strftime("%m/%d/%Y"), day.strftime("%B")):
            assert form not in MESSAGE
    assert str(services.MATCH_MAX_AGE_DAYS) in MESSAGE
