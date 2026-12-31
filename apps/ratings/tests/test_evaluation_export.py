"""What ``matches.csv`` and ``estimates.csv`` of the evaluation export hold
(#789, #862). Made-up data only.

``test_export_evaluation_data_command`` covers the command, the refusals,
the Audit Event, and the writing.
"""

import csv
import hashlib
import hmac
import io
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    ScoringType,
    Team,
)
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.models import GenderDivision, Player
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player
from apps.ratings.engine_dataset import _underage_accounts
from apps.ratings.evaluation_export import (
    ExportedMatches,
    estimates_csv,
    matches_csv,
    read_estimates,
    read_matches,
)
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

KEY = bytes(range(32))
DAY = date(2026, 3, 1)
HEADER = (
    "match_id,played_on,played_at,sequence,rating_format,match_type,event,club,"
    "scoring,points_to,win_by,cap,best_of,team_a,team_b,games,confirmed_teams,"
    "submitted_via,submitter,submitter_team"
)


def _export(key: bytes = KEY) -> ExportedMatches:
    return read_matches(key, removed_accounts=_underage_accounts())


def _table(key: bytes = KEY) -> list[dict[str, str]]:
    text = matches_csv(_export(key).rows).decode()
    return list(csv.DictReader(io.StringIO(text)))


def _row(match: Match) -> dict[str, str]:
    [row] = [row for row in _table() if row["match_id"] == match.public_code]
    return row


def _players(number: int) -> list[Player]:
    return [PlayerFactory.create() for _ in range(number)]


def _singles(a: Player, b: Player, **kwargs: Any) -> Match:
    return saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [a], Team.B: [b]},
        **kwargs,
    )[0]


def _doubles(a: Sequence[Player], b: Sequence[Player], **kwargs: Any) -> Match:
    return saved_match(players={Team.A: a, Team.B: b}, **kwargs)[0]


def _codes(players: Sequence[Player]) -> str:
    return ";".join(sorted(str(player.public_code) for player in players))


def _remove_underage(player: Player) -> None:
    moderator = UserFactory.create(is_staff=True, is_superuser=True)
    remove_underage_player(player, moderator=moderator)


def _submitter_code(tagged_id: str, key: bytes = KEY) -> str:
    return "S-" + hmac.new(key, tagged_id.encode(), hashlib.sha256).hexdigest()[:32]


def test_a_doubles_row_holds_exactly_the_listed_values() -> None:
    players = _players(4)
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    match = _doubles(
        players[:2],
        players[2:],
        event=event,
        games=((11, 4), (7, 11), (11, 9)),
        confirm=((Team.B, 1), (Team.A, 0), (Team.A, 1)),
        submitted_by_user=players[2].account,
        sequence=7,
        played_at=datetime(2026, 3, 1, 18, tzinfo=UTC),
        played_at_utc_offset=-300,
        location="Made-up Park",
    )

    text = matches_csv(_export().rows).decode()

    assert text == (
        f"{HEADER}\n"
        f"{match.public_code},2026-03-01,,0,doubles,tournament,{event.public_code},,"
        f"side_out,11,2,,3,{_codes(players[:2])},{_codes(players[2:])},"
        f"11-4;7-11;11-9,A;B,user,{players[2].public_code},B\n"
    )


def test_a_self_reported_singles_row() -> None:
    a, b = _players(2)
    match = _singles(
        a,
        b,
        games=((15, 14),),
        best_of=1,
        game_target=15,
        win_by=1,
        score_cap=17,
        scoring_type=ScoringType.RALLY,
        confirm=((Team.B, 0),),
        submitted_by_user=a.account,
    )

    row = _row(match)

    assert row["rating_format"] == "singles"
    assert row["match_type"] == "self_reported"
    assert (row["event"], row["club"]) == ("", "")
    assert (row["scoring"], row["points_to"], row["best_of"]) == ("rally", "15", "1")
    assert (row["win_by"], row["cap"]) == ("1", "17")
    assert (row["team_a"], row["team_b"]) == (a.public_code, b.public_code)
    assert row["games"] == "15-14"
    assert row["confirmed_teams"] == "B"
    assert (row["submitter"], row["submitter_team"]) == (a.public_code, "A")


@pytest.mark.parametrize(
    ("confirm", "dispute", "teams"),
    [
        ((), (), ""),
        (((Team.A, 0),), (), "A"),
        (((Team.A, 0),), ((Team.B, 0),), "A"),
    ],
)
def test_only_a_confirm_decision_confirms_for_a_team(
    confirm: tuple[tuple[Team, int], ...],
    dispute: tuple[tuple[Team, int], ...],
    teams: str,
) -> None:
    match = saved_match(event=EventFactory.create(), confirm=confirm, dispute=dispute)[
        0
    ]

    assert _row(match)["confirmed_teams"] == teams


def test_the_club_is_the_matchs_else_its_events_else_empty() -> None:
    own, events_own = ClubFactory.create(), ClubFactory.create()
    event = EventFactory.create(club=events_own)
    both = saved_match(event=event, club=own)[0]
    only_event = saved_match(event=event)[0]
    only_club = saved_match(club=own)[0]

    assert _row(both)["club"] == own.public_code
    assert _row(only_event)["club"] == events_own.public_code
    assert _row(only_club)["club"] == own.public_code
    assert _row(only_club)["event"] == ""


@pytest.mark.parametrize("division", [GenderDivision.MENS, GenderDivision.WOMENS, None])
def test_no_row_shows_a_doubles_category(division: str | None) -> None:
    divisions = (
        None if division is None else {team: (division, division) for team in Team}
    )
    match = saved_match(event=EventFactory.create(), divisions=divisions)[0]
    assert match.rating_format != "doubles"

    row = _row(match)

    assert row["rating_format"] == "doubles"
    assert not re.search("men|mixed", ",".join(row.values()))


def test_rows_are_in_order_of_play_and_numbered_within_their_day() -> None:
    event = EventFactory.create()
    next_day = saved_match(event=event, played_on=DAY + timedelta(days=1), sequence=5)
    late = saved_match(
        event=event,
        played_at=datetime(2026, 3, 1, 20, tzinfo=UTC),
        played_at_utc_offset=0,
    )
    early = saved_match(
        event=event,
        played_at=datetime(2026, 3, 1, 9, tzinfo=UTC),
        played_at_utc_offset=0,
    )
    second = saved_match(event=event, sequence=8)
    first = saved_match(event=event, sequence=3)

    rows = _table()

    ordered = [first, second, early, late, next_day]
    assert [row["match_id"] for row in rows] == [m.public_code for m, _ in ordered]
    assert [row["sequence"] for row in rows] == ["0", "1", "2", "3", "0"]
    assert {row["played_at"] for row in rows} == {""}


def test_a_match_left_out_leaves_no_gap_in_its_day() -> None:
    child, a, b = _players(3)
    event = EventFactory.create()
    _singles(child, a, event=event, sequence=1)
    kept = _singles(a, b, event=event, sequence=2)
    _remove_underage(child)

    assert _row(kept)["sequence"] == "0"


def test_only_matches_that_count_are_rows() -> None:
    a, b = _players(2)
    event = EventFactory.create()
    counted = _singles(a, b, event=event)
    for status in (MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED):
        _singles(a, b, event=event, status=status)
    held = [_singles(a, b, event=event) for _ in range(2)]
    MatchFlag.objects.create(
        match=held[1], duplicate_of=held[0], reason=FlagReason.POSSIBLE_DUPLICATE
    )

    exported = _export()

    assert [row.match_id for row in exported.rows] == [counted.public_code]
    assert (len(exported.players), exported.left_out) == (2, 0)


def test_matches_of_a_player_removed_for_being_under_13_are_left_out() -> None:
    child, a, b = _players(3)
    event = EventFactory.create()
    _singles(child, a, event=event)
    kept = _singles(a, b, event=event)
    _remove_underage(child)

    exported = _export()

    assert [row.match_id for row in exported.rows] == [kept.public_code]
    assert (len(exported.players), exported.left_out) == (2, 1)
    assert str(child.public_code) not in matches_csv(exported.rows).decode()


def test_a_deleted_player_keeps_their_code() -> None:
    gone, a = _players(2)
    match = _singles(
        gone, a, event=EventFactory.create(), submitted_by_user=gone.account
    )
    before = _row(match)
    delete_account(gone.account, actor=gone.account)

    assert _row(match) == before
    assert before["team_a"] == before["submitter"] == gone.public_code


def test_a_submitter_who_did_not_play_has_their_code_and_no_team() -> None:
    [other] = _players(1)
    match = saved_match(event=EventFactory.create(), submitted_by_user=other.account)[0]

    row = _row(match)

    assert (row["submitter"], row["submitter_team"]) == (other.public_code, "")


def test_a_submitter_with_no_player_has_a_keyed_code() -> None:
    account: User = UserFactory.create()
    match = saved_match(event=EventFactory.create(), submitted_by_user=account)[0]

    row = _row(match)

    assert row["submitted_via"] == "user"
    assert row["submitter"] == _submitter_code(f"user:{account.pk}")
    assert re.fullmatch(r"S-[0-9a-f]{32}", row["submitter"])
    assert row["submitter_team"] == ""


def test_a_submitter_removed_for_being_under_13_has_a_keyed_code() -> None:
    child, other = _players(2)
    event = EventFactory.create()
    # Keeps the child's Player, and its code, in the ledger.
    _singles(child, other, event=event)
    match = saved_match(event=event, submitted_by_user=child.account)[0]
    _remove_underage(child)
    assert Player.objects.filter(pk=child.pk).exists()

    assert _row(match)["submitter"] == _submitter_code(f"user:{child.account_id}")


def test_an_account_and_an_application_with_one_id_have_different_codes() -> None:
    account: User = UserFactory.create()
    application = PartnerApplicationFactory.create(pk=account.pk)
    event = EventFactory.create()
    by_user = saved_match(event=event, submitted_by_user=account)[0]
    by_app = saved_match(
        event=event,
        submitted_by_user=None,
        submitted_by_application=application,
        external_id="made-up-1",
    )[0]

    row = _row(by_app)

    assert (row["submitted_via"], row["submitter_team"]) == ("app", "")
    assert row["submitter"] == _submitter_code(f"app:{application.pk}")
    assert row["submitter"] != _row(by_user)["submitter"]


def test_the_same_ledger_and_key_give_the_same_bytes() -> None:
    event = EventFactory.create()
    for _ in range(3):
        saved_match(event=event)

    first = matches_csv(_export().rows)

    assert matches_csv(_export().rows) == first
    assert matches_csv(_export(bytes(32)).rows) != first


def test_who_must_have_accepted_is_everyone_not_deleted() -> None:
    gone, a, sender = _players(3)
    event = EventFactory.create()
    _singles(gone, a, event=event, submitted_by_user=sender.account)
    delete_account(gone.account, actor=gone.account)

    assert _export().accounts == {a.account_id, sender.account_id}


def test_the_number_of_queries_does_not_grow_and_none_reads_a_private_column() -> None:
    def add() -> None:
        saved_match(
            event=EventFactory.create(club=ClubFactory.create()),
            confirm=((Team.A, 0), (Team.B, 0)),
            submitted_by_user=_players(1)[0].account,
        )

    add()
    _export()  # Content types are read once.
    with CaptureQueriesContext(connection) as few:
        _export()
    for _ in range(4):
        add()
    with CaptureQueriesContext(connection) as many:
        assert len(_export().rows) == 5

    assert len(many) == len(few)
    for query in many.captured_queries:
        assert not re.search(
            r"first_name|last_name|birth|gender_division|display_name", query["sql"]
        )


def test_an_empty_ledger_gives_only_the_header() -> None:
    assert matches_csv(_export().rows).decode() == f"{HEADER}\n"


# estimates.csv


def _estimated(*estimates: str | None, **kwargs: Any) -> list[Player]:
    return [
        PlayerFactory.create(
            estimated_rating=None if estimate is None else Decimal(estimate), **kwargs
        )
        for estimate in estimates
    ]


def _estimates() -> str:
    return estimates_csv(read_estimates(_export().players)).decode()


def _estimate_lines(estimates: dict[Player, str]) -> str:
    """The file that should hold these estimates."""
    lines = sorted(
        f"{player.public_code},{value}" for player, value in estimates.items()
    )
    return "".join(f"{line}\n" for line in ["player,estimated_rating", *lines])


def test_estimates_has_one_row_for_each_player_who_gave_one() -> None:
    low, high, middle, none = _estimated("2", "8", "3.5", None)
    event = EventFactory.create()
    _doubles([high, none], [low, middle], event=event)
    # A second match adds no second row.
    _singles(low, high, event=event)

    assert _estimates() == _estimate_lines({low: "2.00", high: "8.00", middle: "3.50"})


def test_estimates_is_only_the_header_when_nobody_gave_one() -> None:
    _singles(*_estimated(None, None), event=EventFactory.create())

    assert _estimates() == "player,estimated_rating\n"


def test_an_empty_ledger_has_no_estimates() -> None:
    _estimated("4.25")

    assert _estimates() == "player,estimated_rating\n"


def test_estimates_leaves_out_whoever_is_in_no_row_as_a_player() -> None:
    a, b, sender, pending = _estimated("4.25", "4.50", "5.00", "5.25")
    event = EventFactory.create()
    _singles(a, b, event=event, submitted_by_user=sender.account)
    _singles(a, pending, event=event, status=MatchStatus.PENDING)

    assert _estimates() == _estimate_lines({a: "4.25", b: "4.50"})


def test_a_removed_estimate_is_not_exported() -> None:
    removed, deleted, kept = _estimated("4.25", "4.50", "5.00")
    event = EventFactory.create()
    _singles(removed, kept, event=event)
    _singles(deleted, kept, event=event)
    update_profile(
        player=removed, actor=removed.account, changes={"estimated_rating": None}
    )
    delete_account(deleted.account, actor=deleted.account)

    assert len(_export().rows) == 2
    assert _estimates() == _estimate_lines({kept: "5.00"})


def test_a_player_removed_for_being_under_13_has_no_estimate() -> None:
    child, only_with_child, a, b = _estimated("4.25", "4.50", "5.00", "5.25")
    event = EventFactory.create()
    _singles(child, only_with_child, event=event)
    _singles(a, b, event=event)
    _remove_underage(child)

    assert _estimates() == _estimate_lines({a: "5.00", b: "5.25"})


def test_a_player_aged_13_to_17_is_in_estimates_like_anyone_else() -> None:
    year = datetime.now(UTC).year - 15
    [minor] = _estimated("3.25", birth_year=year, birth_month=1)
    [adult] = _estimated("3.75")
    _singles(minor, adult, event=EventFactory.create())

    assert _estimates() == _estimate_lines({minor: "3.25", adult: "3.75"})


def test_the_estimates_are_one_query_with_only_the_code_and_the_estimate() -> None:
    _singles(*_estimated("4.25", "4.50"), event=EventFactory.create())
    players = _export().players

    with CaptureQueriesContext(connection) as captured:
        assert len(read_estimates(players)) == 2

    [query] = captured.captured_queries
    selected = query["sql"].partition(" FROM ")[0]
    assert re.findall(r'"(\w+)"(?:,|$)', selected) == [
        "public_code",
        "estimated_rating",
    ]
