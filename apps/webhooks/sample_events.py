"""The made-up data of Webhook Test Events (#88, ADR 0138).

``sample_data`` builds the data of each event type with the functions that
build a real event's (``apps.webhooks.payloads``), from model instances
that are never saved, so a test event cannot drift from a real one. It
reads and writes no row.

The OPEN Codes have the shape of real ones, but their check character is
wrong. ``codes.normalize`` refuses them, so no record can ever have one
and the API finds no record for them.
"""

from typing import Final, assert_never

from django.conf import settings
from django.utils import timezone
from pydantic import BaseModel

from apps.matches.models import Match, MatchStatus, RatingFormat
from apps.players.models import Player
from apps.ratings.models import RatingHistory, RatingState
from apps.webhooks.models import WebhookEventType
from apps.webhooks.payloads import (
    RatingUpdatedData,
    match_data,
    match_updated_data,
    rating_updated_data,
)

PLAYER_CODE: Final = "P-TEST-TEST"
MATCH_CODE: Final = "M-TEST-TEST-TEST"
CORRECTION_CODE: Final = "M-TEST-TEST-NEXT"
EXTERNAL_ID: Final = "open-test-match"
# No row has this id. Both matches name it, as two of one application do.
_NO_APPLICATION: Final = 0


def sample_data(event_type: WebhookEventType) -> BaseModel:
    """The made-up data of one event of ``event_type``."""
    match event_type:
        case WebhookEventType.RATING_UPDATED:
            return _rating_updated()
        case WebhookEventType.MATCH_CONFIRMED:
            return match_data(_match(MATCH_CODE, MatchStatus.CONFIRMED))
        case WebhookEventType.MATCH_UPDATED:
            return match_updated_data(
                _match(MATCH_CODE, MatchStatus.VOIDED),
                _match(CORRECTION_CODE, MatchStatus.CONFIRMED),
            )
        case WebhookEventType.MATCH_DELETED:
            return match_data(_match(MATCH_CODE, MatchStatus.VOIDED))
        case _:
            assert_never(event_type)


def _match(code: str, status: MatchStatus) -> Match:
    return Match(
        public_code=code,
        external_id=EXTERNAL_ID,
        status=status,
        submitted_by_application_id=_NO_APPLICATION,
    )


def _rating_updated() -> RatingUpdatedData:
    """A singles rating that went up a little after a match."""
    spec_version = settings.OPEN_RATING_SPEC_VERSION
    state = RatingState(
        rating_format=RatingFormat.SINGLES,
        rating=3.56,
        reliability=43.5,
        established=False,
        spec_version=spec_version,
        updated_at=timezone.now(),
    )
    history = RatingHistory(
        player=Player(public_code=PLAYER_CODE),
        rating_format=RatingFormat.SINGLES,
        spec_version=spec_version,
    )
    previous = RatingState(rating=3.5, reliability=41.0)
    return rating_updated_data(history, previous, state, match=MATCH_CODE)
