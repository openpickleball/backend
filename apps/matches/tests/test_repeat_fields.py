"""The stored fields behind repeat matches on one day (#712, ADR 0148).

``Match.repeat`` numbers the live matches that share a fingerprint,
``match_number`` is an Organizer's own number for a match in its file, and
``another_match`` says a player told OPEN their report is another match.
Made-up data only.
"""

from typing import Any

import pytest
from django.db import IntegrityError, transaction

from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, Match, MatchFlag
from apps.matches.tests.factories import MatchFactory, raw_update, void_for_test

pytestmark = pytest.mark.django_db

FINGERPRINT = "f" * 64


def _refused(**values: object) -> str:
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        MatchFactory.create(**values)
    return str(error.value)


def test_a_new_match_is_the_first_with_its_scores() -> None:
    match = MatchFactory.create()

    assert (match.repeat, match.match_number, match.another_match) == (0, None, False)


def test_the_same_fingerprint_needs_another_repeat() -> None:
    MatchFactory.create(fingerprint=FINGERPRINT)

    assert "matches_match_fingerprint_repeat_unique_unless_voided" in _refused(
        fingerprint=FINGERPRINT
    )
    assert MatchFactory.create(fingerprint=FINGERPRINT, repeat=1).repeat == 1
    assert "matches_match_fingerprint_repeat" in _refused(
        fingerprint=FINGERPRINT, repeat=1
    )


def test_a_voided_match_frees_its_repeat() -> None:
    void_for_test(MatchFactory.create(fingerprint=FINGERPRINT))

    assert MatchFactory.create(fingerprint=FINGERPRINT).repeat == 0


def test_blank_fingerprints_may_share_a_repeat() -> None:
    MatchFactory.create(participants=False, games=False)
    MatchFactory.create(participants=False, games=False)

    assert Match.objects.filter(fingerprint="", repeat=0).count() == 2


@pytest.mark.parametrize("number", [1, 999_999])
def test_an_organizers_match_may_have_a_number(number: int) -> None:
    match = MatchFactory.create(event=EventFactory.create(), match_number=number)

    assert match.match_number == number


@pytest.mark.parametrize("number", [0, 1_000_000])
def test_a_match_number_is_in_range(number: int) -> None:
    assert "matches_match_match_number" in _refused(
        event=EventFactory.create(), match_number=number
    )


def test_only_an_organizers_match_has_a_number() -> None:
    name = "matches_match_match_number_needs_organizer"
    assert name in _refused(match_number=1)
    assert name in _refused(match_number=1, direct=True)
    assert name in _refused(
        match_number=1, by_application=True, event=EventFactory.create()
    )


def test_only_a_players_match_is_called_another_match() -> None:
    assert MatchFactory.create(another_match=True).another_match
    name = "matches_match_another_match_needs_player"
    assert name in _refused(another_match=True, event=EventFactory.create())
    assert name in _refused(another_match=True, direct=True)


def test_a_signal_flag_may_name_the_same_scores_rule() -> None:
    flag = MatchFlag.objects.create(
        match=MatchFactory.create(),
        reason=FlagReason.UNUSUAL_SUBMISSION,
        rule=FlagRule.SAME_SCORES,
    )

    assert flag.rule == "same_scores"


def test_code_that_predates_the_fields_still_inserts() -> None:
    """The columns have database defaults, so a web process from before the
    release can insert while the migration has already run."""
    defaults: dict[str, Any] = {
        field.name: field.db_default for field in Match._meta.concrete_fields
    }
    assert defaults["repeat"] == 0
    assert defaults["another_match"] is False

    match = MatchFactory.create()
    raw_update(match, repeat=2)
    match.refresh_from_db()
    assert match.repeat == 2
