"""The JSON bodies of webhook events, version 2 (#85, ADR 0135).

Every event is one envelope: ``id``, ``type``, ``version``,
``created_at``, and ``data``, whose shape depends on ``type``.
``docs/partners/webhooks.md`` documents them for partners: change the two
together. Adding a field keeps ``PAYLOAD_VERSION``; removing one,
renaming one, or changing what one means needs a new version. Version 2
removed ``imported_reliability`` (#746, ADR 0150). A Webhook
Test Event (#88, ADR 0138) also has ``test``, always true. No other event
has it.

The payloads are in the partner contract (ADR 0121, "Amendment"): when a
new version comes, OPEN keeps sending the old one for at least six months.
``apps/webhooks/tests/test_payload_contract.py`` pins every promised field
and its type.

A body holds OPEN Codes, rating values, and the partner's own
``external_id``, never a name, a platform player ID, a score, a reason, or
who acted. A rating is never without its reliability, the old one
included. Both ratings are the shown ones (``apps.ratings.shown``, #863,
ADR 0170), and the other values the stored ones, never computed (hard rule
2), so an event and the rating reads agree. An old rating from another
parameter set than the new one's is in other units, so it is not sent
(ADR 0178).
"""

import json
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from django.core.serializers.json import DjangoJSONEncoder
from pydantic import BaseModel

from apps.matches.models import OFFICIAL_RATING_FORMATS, Match
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.reliability import ReliabilityLevel
from apps.ratings.schemas import DEMONSTRATION_RATINGS, rating_out
from apps.ratings.shown import shown_rating
from apps.webhooks.models import WebhookEventType

PAYLOAD_VERSION: Final = 2

# The stored values a rating event shows beside the rating.
# ``reliability_level`` follows from two of them.
_VALUES_AS_STORED: Final = (
    "reliability",
    "provisional",
    "established",
    "spec_version",
)


class RatingUpdatedData(BaseModel):
    """``rating.updated``: a player's rating in one format changed.

    The field names are those of the partner rating reads. ``old_rating``
    and ``old_reliability`` are null for a first rating. ``old_rating`` alone
    is null when the rating before is from another parameter set. When a replay
    removes the rating, the five value fields from ``rating`` to
    ``established`` are null and the old pair is set. ``match`` is the
    match behind the change, only when the application may read it.
    """

    player: str
    rating_format: str
    old_rating: float | None
    old_reliability: float | None
    rating: float | None
    reliability: float | None
    reliability_level: ReliabilityLevel | None
    provisional: bool | None
    established: bool | None
    official: bool
    demonstration: bool
    spec_version: str
    updated_at: datetime
    match: str | None


class MatchData(BaseModel):
    """``match.confirmed`` and ``match.deleted``: the match and its status."""

    match: str
    external_id: str
    status: str


class MatchUpdatedData(MatchData):
    """``match.updated``: the corrected match, now voided, and the match
    that replaces it."""

    correction: str | None
    correction_status: str | None


def _values_sent(state: RatingState) -> tuple[object, ...]:
    return (
        shown_rating(state.rating, state.params_version),
        *(getattr(state, name) for name in _VALUES_AS_STORED),
    )


def rating_shown_changed(
    previous: RatingState | None, state: RatingState | None
) -> bool:
    """True when a value a rating event shows differs between the rating
    before and after a change. A replay moves ``calculated_as_of`` on every
    rating, and most of those change nothing an application sees."""
    if previous is None or state is None:
        return previous is not state
    return _values_sent(previous) != _values_sent(state)


def _old_rating(
    previous: RatingState | None, state: RatingState | None
) -> float | None:
    """The rating before a change as it is sent. A removal has no new rating
    to compare it with, so it keeps the old one whatever its set."""
    if previous is None:
        return None
    if state is not None and state.params_version != previous.params_version:
        return None
    return shown_rating(previous.rating, previous.params_version)


def rating_updated_data(
    history: RatingHistory,
    previous: RatingState | None,
    state: RatingState | None,
    *,
    match: str | None,
) -> RatingUpdatedData:
    """The data of one rating change. ``previous`` is the rating before it
    (None for a first one) and ``state`` the stored rating after it (None
    when a replay removed it). Runs no query for a loaded player."""
    shown = None if state is None else rating_out(state, own=False)
    return RatingUpdatedData(
        player=history.player.public_code,
        rating_format=history.rating_format,
        old_rating=_old_rating(previous, state),
        old_reliability=None if previous is None else previous.reliability,
        rating=None if shown is None else shown.rating,
        reliability=None if shown is None else shown.reliability,
        reliability_level=None if shown is None else shown.reliability_level,
        provisional=None if shown is None else shown.provisional,
        established=None if shown is None else shown.established,
        official=history.rating_format in OFFICIAL_RATING_FORMATS,
        demonstration=DEMONSTRATION_RATINGS,
        spec_version=history.spec_version,
        updated_at=history.created_at if shown is None else shown.updated_at,
        match=match,
    )


def match_data(match: Match) -> MatchData:
    """The data of a match that was confirmed or voided."""
    return MatchData(
        match=match.public_code, external_id=match.external_id, status=match.status
    )


def match_updated_data(match: Match, correction: Match) -> MatchUpdatedData:
    """The data of a corrected match. The correction is named only when the
    same application is its submitter, as in the partner match reads."""
    named = (
        correction.submitted_by_application_id is not None
        and correction.submitted_by_application_id == match.submitted_by_application_id
    )
    return MatchUpdatedData(
        **match_data(match).model_dump(),
        correction=correction.public_code if named else None,
        correction_status=correction.status if named else None,
    )


def event_payload(
    event_id: UUID,
    event_type: WebhookEventType,
    created_at: datetime,
    data: BaseModel,
    *,
    test: bool = False,
) -> dict[str, Any]:
    """The whole body as plain JSON values, with the API's time format.
    ``test`` adds ``"test": true``."""
    body: dict[str, Any] = {
        "id": event_id,
        "type": event_type.value,
        "version": PAYLOAD_VERSION,
        "created_at": created_at,
        "data": data.model_dump(),
    }
    if test:
        body["test"] = True
    plain: dict[str, Any] = json.loads(json.dumps(body, cls=DjangoJSONEncoder))
    return plain
