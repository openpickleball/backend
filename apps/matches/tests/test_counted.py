"""Which matches count, and the signals other issues subscribe to (#26).

A match counts when it is confirmed and no open possible duplicate flag
links it to a match that is not voided. Made-up data only.
"""

from typing import Any

import pytest
from django.dispatch import Signal

from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.admin import disputed_or_held
from apps.matches.models import FlagReason, Match, MatchFlag, MatchStatus
from apps.matches.signals import MatchChange, match_changed, match_confirmed
from apps.matches.tests.factories import MatchFactory, raw_update

pytestmark = pytest.mark.django_db


def _match(status: MatchStatus = MatchStatus.CONFIRMED) -> Match:
    made: Match = MatchFactory.create(games=False, participants=False)
    raw_update(made, status=status)
    made.refresh_from_db()
    return made


def _flag(match: Match, duplicate_of: Match) -> None:
    MatchFlag.objects.create(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=duplicate_of
    )


def _counted() -> set[int]:
    return set(Match.objects.counted().values_list("pk", flat=True))


@pytest.mark.parametrize(
    ("status", "counts"),
    [
        (MatchStatus.CONFIRMED, True),
        (MatchStatus.PENDING, False),
        (MatchStatus.DISPUTED, False),
        (MatchStatus.VOIDED, False),
    ],
)
def test_only_a_confirmed_match_counts(status: MatchStatus, counts: bool) -> None:
    match = _match(status)

    assert (match.pk in _counted()) is counts
    assert match.is_counted() is counts


def test_a_flag_between_live_matches_holds_both() -> None:
    earlier, later = _match(), _match(MatchStatus.PENDING)
    _flag(later, earlier)

    assert _counted() == set()
    assert not earlier.is_counted()


def test_a_flag_to_a_voided_match_holds_nothing() -> None:
    earlier, later = _match(MatchStatus.VOIDED), _match()
    _flag(later, earlier)

    assert _counted() == {later.pk}


def test_a_flag_from_a_voided_match_holds_nothing() -> None:
    earlier, later = _match(), _match(MatchStatus.VOIDED)
    _flag(later, earlier)

    assert _counted() == {earlier.pk}


def _report(status: MatchStatus, fingerprint: str = "") -> Match:
    """A player's report: no Event, no Club, from an Account."""
    made: Match = MatchFactory.create(
        games=False, participants=False, fingerprint=fingerprint
    )
    raw_update(made, status=status)
    made.refresh_from_db()
    return made


def _trusted(kind: str, fingerprint: str = "", repeat: int = 0) -> Match:
    values: dict[str, Any] = (
        {"event": EventFactory.create()} if kind == "event" else {"direct": True}
    )
    made: Match = MatchFactory.create(
        games=False,
        participants=False,
        fingerprint=fingerprint,
        repeat=repeat,
        **values,
    )
    raw_update(made, status=MatchStatus.CONFIRMED)
    made.refresh_from_db()
    return made


@pytest.mark.parametrize("kind", ["event", "direct"])
@pytest.mark.parametrize("report_first", [True, False])
@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.DISPUTED])
def test_an_unconfirmed_report_holds_no_trusted_match(
    kind: str, report_first: bool, status: MatchStatus
) -> None:
    """#712: the report still waits, held itself."""
    report, trusted = _report(status), _trusted(kind)
    _flag(*((trusted, report) if report_first else (report, trusted)))

    assert _counted() == {trusted.pk}
    raw_update(report, status=MatchStatus.CONFIRMED)
    assert _counted() == set()


@pytest.mark.parametrize("report_first", [True, False])
def test_a_confirmed_report_with_the_same_scores_holds_no_trusted_match(
    report_first: bool,
) -> None:
    """One match told twice: the trusted one counts, the report never."""
    report = _report(MatchStatus.CONFIRMED, "a" * 64)
    trusted = _trusted("event", "a" * 64, repeat=1)
    _flag(*((trusted, report) if report_first else (report, trusted)))

    assert _counted() == {trusted.pk}


def test_two_blank_fingerprints_are_not_the_same_scores() -> None:
    report, trusted = _report(MatchStatus.CONFIRMED), _trusted("event")
    _flag(trusted, report)

    assert _counted() == set()


def test_an_unconfirmed_report_still_holds_another_report() -> None:
    earlier, later = _report(MatchStatus.PENDING), _report(MatchStatus.CONFIRMED)
    _flag(later, earlier)

    assert _counted() == set()


def test_an_unconfirmed_trusted_match_still_holds_a_trusted_match() -> None:
    earlier, later = _trusted("direct"), _trusted("event")
    raw_update(earlier, status=MatchStatus.PENDING)
    _flag(later, earlier)

    assert _counted() == set()


@pytest.mark.parametrize("confirmed", [True, False])
def test_every_reader_of_a_hold_follows_the_same_rule(confirmed: bool) -> None:
    """The partner reads, the admin, and the notices hold what
    ``counted()`` holds, and a vouch covers the flag either way."""
    report = _report(MatchStatus.CONFIRMED if confirmed else MatchStatus.PENDING)
    trusted = _trusted("direct")
    _flag(trusted, report)

    def held(match: Match) -> set[bool]:
        mine = Match.objects.filter(pk=match.pk)
        return {
            mine.filter(workflow.held_condition()).exists(),
            disputed_or_held(mine).exists(),
            workflow.flags_holding(match).exists(),
        }

    assert held(trusted) == {confirmed}
    assert held(report) == {True}
    assert workflow._open_holds_of(trusted).count() == 1


def test_is_counted_reads_the_database() -> None:
    match = _match(MatchStatus.PENDING)
    match.status = MatchStatus.CONFIRMED

    assert not match.is_counted()


def test_an_unsaved_match_does_not_count() -> None:
    assert not MatchFactory.build().is_counted()


def test_the_signals_exist() -> None:
    assert isinstance(match_confirmed, Signal)
    assert isinstance(match_changed, Signal)
    assert {change.value for change in MatchChange} == {
        "void",
        "edit",
        "dispute",
        "hold",
        "release",
    }
