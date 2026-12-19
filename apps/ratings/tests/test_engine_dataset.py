"""The de-identified match dataset (#485). Made-up data only.

What a copy holds, whose matches are in it, and what it must not say.
``test_export_engine_dataset_command`` covers the command, the file, and
the Audit Event.

Sides, player order, and match order are random. The tests of them repeat
enough matches that chance fails one less than once in 10^9 runs.
"""

import json
import re
import secrets
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.utils import timezone

from apps.accounts.agreements import record_acceptance
from apps.accounts.deletion import delete_account
from apps.accounts.models import Agreement, AgreementAcceptance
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
    MatchType,
    Team,
)
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player
from apps.ratings import engine_dataset
from apps.ratings.engine_dataset import (
    DatasetMatch,
    EngineDataset,
    build_engine_dataset,
    dataset_json,
)
from apps.ratings.tests.builders import saved_match

if TYPE_CHECKING:
    from pytest_django.fixtures import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

REPEATS = 40
CODE = re.compile(r"[0-9a-f]{16}")
FIRST_DAY = date(2026, 3, 1)


def _singles(a: Player, b: Player, **kwargs: Any) -> Match:
    kwargs.setdefault("event", EventFactory.create(kind=EventKind.TOURNAMENT))
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES, players={Team.A: [a], Team.B: [b]}, **kwargs
    )
    return match


def _doubles(a: list[Player], b: list[Player], **kwargs: Any) -> Match:
    kwargs.setdefault("event", EventFactory.create(kind=EventKind.TOURNAMENT))
    match, _ = saved_match(players={Team.A: a, Team.B: b}, **kwargs)
    return match


def _players(number: int) -> list[Player]:
    return [PlayerFactory.create() for _ in range(number)]


def _accept_only(player: Player, *versions: tuple[int, int]) -> None:
    """Replace the Account's acceptances with these (Terms, Privacy) versions."""
    AgreementAcceptance.objects.filter(account_id=player.account_id).delete()
    for terms, privacy in versions:
        record_acceptance(
            player.account,
            {
                Agreement.TERMS_OF_SERVICE.value: terms,
                Agreement.PRIVACY_POLICY.value: privacy,
            },
            timezone.now(),
        )


def _remove_underage(player: Player) -> None:
    moderator = UserFactory.create(is_staff=True, is_superuser=True)
    remove_underage_player(player, moderator=moderator)


def _codes(match: DatasetMatch) -> set[str]:
    return {code for team in match.teams for code in team}


def _score_codes(dataset: EngineDataset) -> dict[int, set[str]]:
    """Each match's codes, by the score that marks the match in the test."""
    return {min(match.games[0]): _codes(match) for match in dataset.matches}


def _strings(value: object) -> list[str]:
    """Every text value in parsed JSON, keys left out."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [value] if isinstance(value, str) else []


def _numbers(value: object) -> list[int]:
    """Every number in parsed JSON, in the file's order."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [number for item in value for number in _numbers(item)]
    return [value] if isinstance(value, int) else []


def test_the_file_holds_exactly_the_listed_fields() -> None:
    a, b, c, d = _players(4)
    _singles(a, b, games=((11, 4), (7, 11), (11, 9)))
    _doubles([a, b], [c, d], games=((11, 2),), event=None)

    data = json.loads(dataset_json(build_engine_dataset()))

    assert list(data) == ["format_version", "export_id", "matches"]
    assert data["format_version"] == 1
    assert re.fullmatch(r"[0-9a-f]{32}", data["export_id"])
    assert len(data["matches"]) == 2
    for match in data["matches"]:
        assert list(match) == ["date", "format", "match_type", "teams", "games"]
        assert date.fromisoformat(match["date"])
        assert len(match["teams"]) == 2
        for team in match["teams"]:
            assert all(CODE.fullmatch(code) for code in team)
        for game in match["games"]:
            assert [type(score) for score in game] == [int, int]
    by_format = {match["format"]: match for match in data["matches"]}
    assert set(by_format) == {"singles", "doubles"}
    assert by_format["singles"]["match_type"] == "tournament"
    assert by_format["doubles"]["match_type"] == "self_reported"
    assert [len(team) for team in by_format["singles"]["teams"]] == [1, 1]
    assert [len(team) for team in by_format["doubles"]["teams"]] == [2, 2]
    assert by_format["singles"]["games"] in (
        [[11, 4], [7, 11], [11, 9]],
        [[4, 11], [11, 7], [9, 11]],
    )


@pytest.mark.parametrize("kind", EventKind.values)
def test_the_match_type_is_the_stored_one(kind: str) -> None:
    a, b = _players(2)
    _singles(a, b, event=EventFactory.create(kind=kind))

    [match] = build_engine_dataset().matches

    assert match.match_type == kind
    assert match.match_type in MatchType.values


def test_only_matches_that_count_are_included() -> None:
    a, b = _players(2)
    _singles(a, b, games=((11, 1),))
    for score, status in enumerate(
        (MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED), start=2
    ):
        _singles(a, b, games=((11, score),), status=status)
    held = [_singles(a, b, games=((11, score),)) for score in (5, 6)]
    MatchFlag.objects.create(
        match=held[1], duplicate_of=held[0], reason=FlagReason.POSSIBLE_DUPLICATE
    )

    assert set(_score_codes(build_engine_dataset())) == {1}


def test_a_live_player_has_one_code_in_an_export() -> None:
    star, *others = _players(4)
    for score, other in enumerate(others):
        _singles(star, other, games=((11, score),))

    codes = _score_codes(build_engine_dataset())

    assert len(codes[0] & codes[1] & codes[2]) == 1
    assert len(codes[0] | codes[1] | codes[2]) == 4


def test_two_exports_share_no_code_and_no_export_id() -> None:
    a, b = _players(2)
    _singles(a, b)

    first, second = build_engine_dataset(), build_engine_dataset()

    assert not _codes(first.matches[0]) & _codes(second.matches[0])
    assert first.export_id != second.export_id


def test_a_repeated_random_code_is_drawn_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = _players(2)
    _singles(a, b)
    drawn = iter(["0" * 16, "0" * 16, "1" * 16])
    monkeypatch.setattr(
        secrets,
        "token_hex",
        lambda size: next(drawn) if size == 8 else "2" * 2 * size,
    )

    [match] = build_engine_dataset().matches

    assert _codes(match) == {"0" * 16, "1" * 16}


def test_a_deleted_player_has_a_new_code_in_every_match() -> None:
    gone, partner, *rivals = _players(4)
    for score in range(3):
        _doubles([gone, partner], rivals, games=((11, score),))
    delete_account(gone.account, actor=gone.account)

    dataset = build_engine_dataset()

    codes = _score_codes(dataset)
    assert len(codes) == 3
    # The partner and the two rivals keep theirs.
    assert len(codes[0] & codes[1] & codes[2]) == 3
    assert len(codes[0] | codes[1] | codes[2]) == 3 + 3
    assert dataset.counts.live_players == 3


def test_matches_of_a_player_removed_for_being_under_13_are_left_out() -> None:
    child, a, b = _players(3)
    _singles(child, a, games=((11, 1),))
    _singles(a, b, games=((11, 2),))
    _remove_underage(child)

    dataset = build_engine_dataset()

    assert set(_score_codes(dataset)) == {2}
    assert dataset.counts.left_out == 1


def test_matches_of_players_aged_13_to_17_are_included() -> None:
    minor = PlayerFactory.create(minor=True)
    [adult] = _players(1)
    _singles(minor, adult)

    assert len(build_engine_dataset().matches) == 1


@pytest.mark.parametrize(
    ("versions", "included"),
    [
        ([(5, 15)], True),
        ([(6, 20)], True),
        ([(5, 14), (6, 15)], True),
        ([(4, 20)], False),
        ([(6, 14)], False),
        ([], False),
    ],
)
def test_every_player_must_have_accepted_the_versions_that_state_the_purpose(
    versions: list[tuple[int, int]], included: bool
) -> None:
    first, *others = _players(4)
    _doubles([others[0], first], others[1:])
    _accept_only(first, *versions)

    dataset = build_engine_dataset()

    assert len(dataset.matches) == int(included)
    assert dataset.counts.left_out == int(not included)


def test_an_account_staff_turned_off_is_not_a_deleted_one() -> None:
    off, a, b = _players(3)
    _singles(off, a, games=((11, 1),))
    _singles(off, b, games=((11, 2),))
    off.account.is_active = False
    off.account.save(update_fields=["is_active"])

    codes = _score_codes(build_engine_dataset())

    assert len(codes[1] & codes[2]) == 1

    _accept_only(off)

    assert build_engine_dataset().matches == ()


def _after_reading_acceptances(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]
) -> None:
    original = engine_dataset._accepted_accounts

    def read_then_change() -> set[int]:
        accepted = original()
        change()
        return accepted

    monkeypatch.setattr(engine_dataset, "_accepted_accounts", read_then_change)


def test_an_under_13_removal_during_the_build_leaves_the_match_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child, other = _players(2)
    _singles(child, other)
    _after_reading_acceptances(monkeypatch, lambda: _remove_underage(child))

    assert build_engine_dataset().matches == ()


def test_a_deletion_during_the_build_leaves_the_match_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone, other = _players(2)
    _singles(gone, other)
    original = engine_dataset._accepted_accounts

    def delete_then_read() -> set[int]:
        delete_account(gone.account, actor=gone.account)
        return original()

    monkeypatch.setattr(engine_dataset, "_accepted_accounts", delete_then_read)

    assert build_engine_dataset().matches == ()


def test_every_date_moves_by_the_same_days() -> None:
    a, b = _players(2)
    days = [0, 1, 8, 30, 365]
    for score, day in enumerate(days):
        _singles(a, b, games=((11, score),), played_on=FIRST_DAY + timedelta(days=day))

    matches = build_engine_dataset().matches

    moved = {min(match.games[0]): match.date for match in matches}
    offsets = {
        moved[score] - (FIRST_DAY + timedelta(days=day))
        for score, day in enumerate(days)
    }
    assert len(offsets) == 1
    [offset] = offsets
    assert timedelta(days=-36_500) <= offset <= timedelta(days=-3_650)
    # Matches are ordered by the moved date.
    assert [match.date for match in matches] == sorted(moved.values())


def test_the_offset_is_drawn_again_for_each_export_and_never_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = _players(2)
    _singles(a, b, played_on=FIRST_DAY)
    sizes: list[int] = []

    def draw(size: int) -> int:
        sizes.append(size)
        return 0 if len(sizes) == 1 else size - 1

    monkeypatch.setattr(secrets, "randbelow", draw)

    moved = [build_engine_dataset().matches[0].date for _ in range(2)]

    assert moved == [
        FIRST_DAY - timedelta(days=3_650),
        FIRST_DAY - timedelta(days=36_500),
    ]
    assert len(sizes) == 2


def test_the_sides_and_the_order_on_one_date_are_random() -> None:
    a, b = _players(2)
    for number in range(REPEATS):
        _singles(a, b, games=((100, number), (number, 100)))

    matches = build_engine_dataset().matches

    numbers = [min(match.games[0]) for match in matches]
    assert sorted(numbers) == list(range(REPEATS))
    assert numbers != sorted(numbers)
    assert numbers != sorted(numbers, reverse=True)
    # Team A won every first game, so a first score of 100 means A is first.
    a_first = [match.games[0][0] == 100 for match in matches]
    assert set(a_first) == {True, False}
    # The scores of every game and the players move with the side.
    winners = {
        match.teams[0 if first else 1]
        for match, first in zip(matches, a_first, strict=True)
    }
    assert len(winners) == 1
    for match, first in zip(matches, a_first, strict=True):
        assert (match.games[1][1] == 100) == first


def test_the_order_of_the_players_in_a_team_is_random() -> None:
    a = _players(2)
    b = _players(2)
    for number in range(REPEATS):
        _doubles(a, b, games=((100, number),))

    matches = build_engine_dataset().matches

    winners = {match.teams[0 if match.games[0][0] == 100 else 1] for match in matches}
    assert len(winners) == 2
    assert len({frozenset(team) for team in winners}) == 1


def test_nothing_from_the_source_rows_is_in_the_text() -> None:
    club = ClubFactory.create(name="Madeup Pickleball Club")
    home_club = ClubFactory.create(name="Madeup Home Club")
    event = EventFactory.create(kind=EventKind.LEAGUE, name="Madeup Winter League")
    people = [
        PlayerFactory.create(
            first_name=f"Firstname{n}",
            last_name=f"Lastname{n}",
            city=f"Madeupton{n}",
            region=f"Madeupshire{n}",
            gender_division=GenderDivision.MENS,
            home_club=home_club,
        )
        for n in range(4)
    ]
    match, _ = saved_match(
        players={Team.A: people[:2], Team.B: people[2:]},
        event=event,
        club=club,
        by_application=True,
        external_id="external-id-485",
        location="Madeup Courts",
        event_label="Madeup Event Label",
        bracket_label="Madeup Bracket Label",
        # 18:47 on the day played, where it was played.
        played_at=datetime(2026, 3, 1, 23, 47, tzinfo=UTC),
        played_at_utc_offset=-300,
        sequence=4321,
        games=((11, 5), (8, 11), (11, 9)),
    )
    assert match.submitted_by_application is not None
    for number, player in enumerate(people[:3]):
        PlatformPlayerLink.objects.create(
            application=match.submitted_by_application,
            platform_player_id=f"platform-player-{number}",
            player=player,
            source=LinkSource.OAUTH_LINKED,
            confirmed_by=player.account,
            confirmed_at=timezone.now(),
        )
    delete_account(people[3].account, actor=people[3].account)

    dataset = build_engine_dataset()
    text = dataset_json(dataset)

    secret = [
        match.public_code,
        match.rating_format,
        "external-id-485",
        "platform-player",
        "Madeup",
        "deleted",
        "Deleted",
        event.public_code,
        club.public_code,
        home_club.public_code,
        "mens",
        "23:47",
        "18:47",
    ]
    for player in people:
        secret += [
            player.public_code,
            player.first_name,
            player.last_name,
            player.display_name,
            player.account.email,
            player.city,
            player.region,
        ]
    assert [value for value in secret if not value or value in text] == []
    assert str(match.played_on) not in text
    assert str(timezone.now().date()) not in text
    # Every value left is a code, a moved date, or a score.
    [only] = dataset.matches
    expected = {dataset.export_id, only.date.isoformat(), "doubles", "league"}
    data = json.loads(text)
    strings = _strings(data)
    assert set(strings) == expected | _codes(only)
    # The only numbers are the format version and the scores, so no birth
    # year, sequence, or offset.
    scores = [score for game in only.games for score in game]
    assert sorted(scores) == [5, 8, 9, 11, 11, 11]
    assert _numbers(data) == [1, *scores]
    for player in people:
        assert player.birth_year not in _numbers(data)
        assert str(player.birth_year) not in strings


def test_the_number_of_queries_does_not_grow_with_the_matches(
    django_assert_num_queries: "DjangoAssertNumQueries",
) -> None:
    a, b, c, d = _players(4)
    _doubles([a, b], [c, d])
    build_engine_dataset()  # Warms the content type cache.

    with django_assert_num_queries(5):
        build_engine_dataset()
    for _ in range(10):
        _doubles([*_players(1), b], [c, d])
    with django_assert_num_queries(5):
        build_engine_dataset()


def test_no_encrypted_field_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.encryption import fields

    a, b = _players(2)
    _singles(a, b)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("An encrypted field was read.")

    monkeypatch.setattr(fields.EncryptedFieldMixin, "from_db_value", refuse)

    assert len(build_engine_dataset().matches) == 1


def test_an_empty_ledger_gives_an_empty_dataset() -> None:
    dataset = build_engine_dataset()

    assert dataset.matches == ()
    assert dataset.counts.live_players == 0
