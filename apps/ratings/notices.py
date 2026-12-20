"""Rating Notices: one daily email about a player's rating changes (#58,
ADR 0145).

``note_rating_change()`` runs inside every rating change, from the
``rating_changed`` receiver, and marks the player's ``RatingNotice`` when
the change is one to tell them about: an official rating (singles or
doubles) whose number of matches changed, or a first rating. A doubles
category never is, since it can reveal a gender division (ADR 0024).

Nothing is stored or sent while ``RATING_CHANGE_EMAILS_ENABLED`` is off:
the Privacy Policy must list the email first. Nothing here computes a
rating (hard rule 2). Log lines hold row ids, counts, and error classes
only.

Lock order: a rating change holds the Player, then takes the notice row.
"""

import logging
from dataclasses import dataclass
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.matches.models import OFFICIAL_RATING_FORMATS, OfficialRatingFormat
from apps.players.models import Player
from apps.ratings.models import (
    RatingChangeKind,
    RatingHistory,
    RatingNotice,
    RatingState,
)

logger = logging.getLogger(__name__)

# Each official rating's marker on RatingNotice.
_MARKERS: Final = {
    OfficialRatingFormat.DOUBLES.value: "doubles_since",
    OfficialRatingFormat.SINGLES.value: "singles_since",
}
# A replay under another one of these moves everyone's rating.
_RULES: Final = ("engine_version", "spec_version", "parameter_fingerprint")


def note_rating_change(
    history: RatingHistory, previous: RatingState | None, state: RatingState | None
) -> None:
    """Mark ``history``'s player's notice when the change calls for an email.

    Called in the rating change's transaction, with ``rating_changed``'s
    values. The work runs in a savepoint and a failure is logged by the
    player's row id and the error class, so it never undoes or fails the
    rating change. Only the task's soft time limit passes through. The
    checks that need no query come first, so a replay that changed no
    player's matches runs none for this.
    """
    if not settings.RATING_CHANGE_EMAILS_ENABLED:
        return
    if history.rating_format not in OFFICIAL_RATING_FORMATS or state is None:
        return
    if previous is not None and not _from_own_matches(history, previous, state):
        return
    try:
        with transaction.atomic():
            _mark(history)
    except SoftTimeLimitExceeded:
        raise
    # The broad catch is safe: the savepoint rolled back, and the rating
    # change matters more than an email about it.
    except Exception as exc:
        logger.warning(
            "Could not store the rating notice for player %s (%s).",
            history.player_id,
            type(exc).__name__,
        )


def _from_own_matches(
    history: RatingHistory, previous: RatingState, state: RatingState
) -> bool:
    """Whether the player's own matches changed the rating.

    A replay also moves ratings because time passed or other players'
    matches changed, and then the number of matches stays the same. A
    replay under other rules moves everyone's, so it never counts. A live
    update is not held to that: the first one after an engine release
    always names a new version.
    """
    if previous.matches_played == state.matches_played:
        return False
    return history.kind != RatingChangeKind.REPLAY or all(
        getattr(previous, name) == getattr(state, name) for name in _RULES
    )


def _mark(history: RatingHistory) -> None:
    """Set the rating's marker to ``history`` unless an earlier one waits.

    The notice row is locked even when its marker is set already. The
    sender clears the markers under the same lock, so it either waits for
    this change and reads the new rating, or this change waits for it and
    marks the notice again.
    """
    wanted = Player.objects.filter(
        pk=history.player_id, rating_change_emails=True, account__is_active=True
    )
    if not wanted.exists():
        return
    notice, _ = RatingNotice.objects.select_for_update().get_or_create(
        player_id=history.player_id
    )
    marker = _MARKERS[history.rating_format]
    if getattr(notice, f"{marker}_id") is not None:
        return
    setattr(notice, marker, history)
    if notice.waiting_since is None:
        notice.waiting_since = timezone.now()
    notice.save(update_fields=[marker, "waiting_since"])


@dataclass(frozen=True)
class RatingNoticeRun:
    sent: int = 0


def send_rating_notices() -> RatingNoticeRun:
    return RatingNoticeRun()
