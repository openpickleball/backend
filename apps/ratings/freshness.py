"""Whether ratings are keeping up, for the public status page (#140, ADR 0069).

``rating_freshness()`` returns times and versions only: no rating, no
player, Match, Club, or Event, and no row id (it reads the snapshot row's
id only to probe refusals). Each read is an indexed range or lookup, so
the public operation stays cheap at any ledger size:

- The engine snapshot row for the loaded config, by its unique parameter
  fingerprint, reading only its row id and ``updated_at``, never the
  snapshot JSON. Every live update and every replay saves that row in
  the same transaction as its rating changes, so ``updated_at`` is when ratings were last brought
  up to date. A live update that changes nothing can also create the row
  empty, so on a new database it can name a time with no rating change.
- The oldest pending ``RatingReplayRequest`` (index on ``created_at``).
- The oldest counted Match recorded after that snapshot write (index on
  ``status, created_at``) that the engine has not refused on that row in
  a live update (a ``LiveUpdateRefusal``, probed through its unique index,
  #424). Such a Match cannot be in the ratings yet. A refused Match waits
  for the next replay by design, so it is not pending. The range walks
  past refused Matches one index probe each, at most those recorded
  since the last snapshot write. With no row for the loaded config,
  every counted Match is pending.
- The latest ``RatingReplay``, by row id (replays serialize on the
  snapshot row, so the latest id is the latest replay).

What it misses: a Match recorded before the last snapshot write and
confirmed after it is not seen as pending (ADR 0069).
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.matches.models import Match
from apps.ratings.engine_adapter import engine_version, live_config
from apps.ratings.models import (
    EngineSnapshot,
    LiveUpdateRefusal,
    RatingReplay,
    RatingReplayRequest,
)

FreshnessStatus = Literal["ok", "delayed"]


@dataclass(frozen=True)
class RatingFreshness:
    """Whether ratings are keeping up, in times and versions only."""

    status: FreshnessStatus
    last_rating_update_at: datetime | None
    oldest_pending_age_seconds: int | None
    spec_version: str
    engine_version: str
    last_replay_as_of: date | None
    last_replay_config_version: str | None


def _oldest_pending(
    snapshot_id: int | None, snapshot_updated_at: datetime | None
) -> datetime | None:
    """When the oldest change not yet in ratings was recorded, or None.

    ``snapshot_id`` and ``snapshot_updated_at`` are the loaded config's
    snapshot row, or None when it has none.
    """
    request: datetime | None = (
        RatingReplayRequest.objects.order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    matches = Match.objects.counted()
    if snapshot_id is not None and snapshot_updated_at is not None:
        refused = LiveUpdateRefusal.objects.filter(
            snapshot_id=snapshot_id, match=OuterRef("pk")
        )
        matches = matches.filter(created_at__gt=snapshot_updated_at).exclude(
            Exists(refused)
        )
    match: datetime | None = (
        matches.order_by("created_at").values_list("created_at", flat=True).first()
    )
    found = [moment for moment in (request, match) if moment is not None]
    return min(found) if found else None


def rating_freshness() -> RatingFreshness:
    """Whether ratings are keeping up with the ledger.

    ``delayed`` when the oldest change not yet in ratings is older than
    ``OPEN_RATING_DELAY_THRESHOLD_SECONDS``. A quiet period with nothing
    pending is ``ok``, and so is a database with no ratings yet.
    """
    now = timezone.now()
    snapshot = (
        EngineSnapshot.objects.filter(
            parameter_fingerprint=live_config().parameter_fingerprint
        )
        .values("pk", "updated_at")
        .first()
    )
    snapshot_id: int | None = None if snapshot is None else snapshot["pk"]
    snapshot_updated_at: datetime | None = (
        None if snapshot is None else snapshot["updated_at"]
    )
    oldest = _oldest_pending(snapshot_id, snapshot_updated_at)
    age = None if oldest is None else max(0, int((now - oldest).total_seconds()))
    delayed = age is not None and age > settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS
    replay = (
        RatingReplay.objects.order_by("-pk").values("as_of", "config_version").first()
    )
    return RatingFreshness(
        status="delayed" if delayed else "ok",
        last_rating_update_at=snapshot_updated_at,
        oldest_pending_age_seconds=age,
        spec_version=settings.OPEN_RATING_SPEC_VERSION,
        engine_version=engine_version(),
        last_replay_as_of=None if replay is None else replay["as_of"],
        last_replay_config_version=(
            None if replay is None else replay["config_version"]
        ),
    )
