"""The player's own estimated rating changes nothing and goes nowhere
(issue #862, ADR 0150): ratings, history, and rankings are the same with
and without it, and only the player's own reads and the private evaluation
export name it. Made-up data only.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, OfficialRatingFormat, Team
from apps.players.models import GenderDivision
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.rankings import ranking_page
from apps.ratings.services import (
    SUMMARY_FIELDS,
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match
from scripts.partner_contract import partner_document

ROOT = Path(settings.BASE_DIR)
# Every production module that may name the estimate: the parser, the
# Player's own code, sign-up, the player's data export, Account deletion, and
# the maintainer's evaluation export.
MAY_NAME_IT = {
    "apps/accounts/deletion.py",
    "apps/accounts/forms.py",
    "apps/exports/builder.py",
    "apps/exports/schemas.py",
    "apps/players/api.py",
    "apps/players/estimate.py",
    "apps/players/migrations/0033_estimated_rating.py",
    # Only as the migration it depends on.
    "apps/players/migrations/0034_club_memberships.py",
    "apps/players/models.py",
    "apps/players/schemas.py",
    "apps/players/services.py",
    "apps/players/signup.py",
    "apps/ratings/evaluation_export.py",
}
OWN_SCHEMAS = {
    "ExportSignupHoldOut",
    "MyPlayerOut",
    "PlayerCreateIn",
    "PlayerUpdateIn",
    "SignupDetailsOut",
}


def _rated_with(
    estimates: list[Decimal | None], *, remove: bool = False
) -> dict[str, list[Any]]:
    """Live updates, a full replay, and the ranking of one fixed ledger.

    Rolled back at the end, so every call rates the same ledger from
    nothing. Players are named by their position, not their OPEN Code.
    ``remove`` makes every player remove their estimate before the replay.
    """
    with transaction.atomic():
        players = [
            PlayerFactory.create(
                birth_year=1985,
                birth_month=5,
                gender_division=GenderDivision.MENS,
                estimated_rating=estimate,
            )
            for estimate in estimates
        ]
        position = {player.pk: n for n, player in enumerate(players)}
        a, b, c, d = players
        for day, (one, two) in enumerate([(a, b), (c, d), (a, c), (b, d)], start=1):
            match, _ = saved_match(
                match_format=MatchFormat.SINGLES,
                players={Team.A: [one], Team.B: [two]},
                played_on=date(2026, 3, day),
                event=EventFactory.create(kind=EventKind.TOURNAMENT),
            )
            assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
        if remove:
            for player in players:
                update_profile(
                    player=player,
                    actor=player.account,
                    changes={"estimated_rating": None},
                )
        recompute_ratings(as_of=date(2026, 4, 30))
        result = {
            "ratings": sorted(
                [
                    position[state.player_id],
                    state.rating_format,
                    *(getattr(state, name) for name in SUMMARY_FIELDS),
                ]
                for state in RatingState.objects.all()
            ),
            "history": [
                [
                    position[row.player_id],
                    row.rating_format,
                    row.kind,
                    row.delta,
                    *(getattr(row, name) for name in SUMMARY_FIELDS),
                ]
                for row in RatingHistory.objects.order_by("pk")
            ],
        }
        # Four matches are too few for a place in a ranking.
        QuerySet(RatingState).update(established=True)
        page = ranking_page(
            OfficialRatingFormat.SINGLES, None, offset=0, limit=10, depth=10, minimum=1
        )
        result["ranking"] = sorted(
            [entry.rank, position[entry.state.player_id], entry.state.rating]
            for entry in page.entries
        )
        transaction.set_rollback(True)
    return result


@pytest.mark.django_db
def test_ratings_history_and_rankings_are_the_same_with_any_estimate() -> None:
    low, high = Decimal("2.00"), Decimal("8.00")

    without = _rated_with([None] * 4)

    assert len(without["ratings"]) == 4
    assert len(without["ranking"]) == 4
    assert without["history"]
    assert _rated_with([low] * 4) == without
    assert _rated_with([high] * 4) == without
    assert _rated_with([low, high, None, low]) == without
    assert _rated_with([low, high, None, low], remove=True) == without


def test_only_the_listed_modules_name_the_estimate() -> None:
    found = {
        str(path.relative_to(ROOT))
        for folder in ("apps", "config", "scripts", "templates")
        for path in (ROOT / folder).rglob("*")
        if path.suffix in {".py", ".html", ".txt", ".js"}
        and "tests" not in path.parts
        and "estimated_rating" in path.read_text(encoding="utf-8")
    }

    assert found == MAY_NAME_IT


def _document() -> dict[str, Any]:
    text = (ROOT / "openapi" / "openapi.json").read_text(encoding="utf-8")
    document: dict[str, Any] = json.loads(text)
    return document


def test_only_the_own_account_schemas_name_the_estimate() -> None:
    document = _document()
    schemas = document["components"]["schemas"]

    named = {
        name
        for name, schema in schemas.items()
        if any(
            key.startswith("estimated_rating") for key in schema.get("properties", ())
        )
    }

    assert named == OWN_SCHEMAS


def _reached(document: dict[str, Any], node: object, seen: set[str]) -> None:
    """Add to ``seen`` the name of every component schema ``node`` uses."""
    if isinstance(node, list):
        for item in node:
            _reached(document, item, seen)
    elif isinstance(node, dict):
        name = str(node.get("$ref", "")).rpartition("/")[2]
        if name and name not in seen:
            seen.add(name)
            _reached(document, document["components"]["schemas"].get(name), seen)
        for value in node.values():
            _reached(document, value, seen)


def test_no_partner_operation_uses_a_schema_with_the_estimate() -> None:
    document = _document()
    partner_paths = partner_document(document)["paths"]
    assert partner_paths
    seen: set[str] = set()

    _reached(document, partner_paths, seen)

    assert seen
    assert not seen & OWN_SCHEMAS
    assert "estimated_rating" not in json.dumps(partner_paths)
