"""The Void Dispute row (#586, ADR 0131). Made-up data only.

One row per Match and Player: a Player disputes an Organizer's void of
their match once. Open while ``outcome`` is blank and ``closed_at`` empty.
"""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.matches.models import Match, VoidDispute, VoidDisputeOutcome
from apps.matches.tests.factories import MatchFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match() -> Match:
    made: Match = MatchFactory.create()
    return made


@pytest.fixture
def player(match: Match) -> Player:
    return match.participants.select_related("player")[0].player


def test_a_new_dispute_is_open(match: Match, player: Player) -> None:
    row = VoidDispute.objects.create(match=match, player=player)

    assert row.created_at is not None
    assert row.closed_at is None
    assert row.outcome == ""
    assert str(row) == f"{match.public_code} void dispute"


def test_the_outcomes() -> None:
    assert VoidDisputeOutcome.values == [
        "withdrawn",
        "upheld",
        "restored",
        "corrected",
        "expired",
    ]


def test_a_player_disputes_a_void_once(match: Match, player: Player) -> None:
    VoidDispute.objects.create(match=match, player=player)

    with pytest.raises(IntegrityError) as error, transaction.atomic():
        VoidDispute.objects.create(match=match, player=player)

    assert "matches_voiddispute_once_per_player" in str(error.value)


@pytest.mark.parametrize(
    ("outcome", "closed"), [("", True), (VoidDisputeOutcome.UPHELD, False)]
)
def test_the_outcome_and_the_closing_time_are_set_together(
    match: Match, player: Player, outcome: str, closed: bool
) -> None:
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        VoidDispute.objects.create(
            match=match,
            player=player,
            outcome=outcome,
            closed_at=timezone.now() if closed else None,
        )

    assert "matches_voiddispute_closed_with_outcome" in str(error.value)


def test_an_unknown_outcome_is_refused(match: Match, player: Player) -> None:
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        VoidDispute.objects.create(
            match=match, player=player, outcome="other", closed_at=timezone.now()
        )

    assert "matches_voiddispute_" in str(error.value)


def test_a_bad_link_never_echoes_the_value(match: Match) -> None:
    row = VoidDispute(match=match)
    row.player_id = "made-up name"
    with pytest.raises(ValidationError) as error:
        row.clean_fields()

    assert error.value.message_dict["player"] == ["Choose an existing player."]
    assert "made-up name" not in str(error.value)


def test_a_player_who_disputed_cannot_be_deleted(match: Match) -> None:
    # A Player in no match, so only the dispute's own link protects it.
    other: Player = PlayerFactory.create()
    row = VoidDispute.objects.create(match=match, player=other)

    with pytest.raises(ProtectedError) as error:
        other.delete()

    assert error.value.protected_objects == {row}
