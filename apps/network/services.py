"""Network stats: rounded counts across all of OPEN (#580, ADR 0143).

``refresh_network_snapshot()`` (the beat task, every 15 minutes) counts,
passes every count through ``published_count()`` at once, and replaces
the one ``NetworkSnapshot`` row. The exact counts never leave it: they
are not stored, returned, or logged. The public operation reads only the
stored row.

What each count holds:

- Matches: those that count toward ratings now (``Match.objects.counted()``),
  so never a pending, disputed, or voided match, or one held as a
  possible duplicate.
- Rated players: players with a stored rating in an official rating,
  provisional or not, whose Account is active. A deleted Account is
  inactive.
- Active Events: Events with a counted match played in the window.
- Active Organizers: the Organizers of those Events that are verified now.
- Partner Applications: approved, and not suspended, revoked, or still
  sandbox only.

The window is every match played on or after the UTC date 29 days ago. It
has no upper end: a match just played in a time zone ahead can be dated
tomorrow in UTC, and it counts too.
"""

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING, Final, cast

from django.db.models import Count, Q
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.matches.models import Match, OfficialRatingFormat
from apps.network.models import COUNT_FLOOR, COUNT_STEP, SNAPSHOT_PK, NetworkSnapshot
from apps.ratings.models import RatingReplay, RatingState

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

logger = logging.getLogger(__name__)

WINDOW_DAYS: Final = 30


def published_count(exact: int) -> int | None:
    """What OPEN publishes for ``exact``: the one place with the rule.

    None under ``COUNT_FLOOR``, a true zero included; otherwise rounded
    down to a multiple of ``COUNT_STEP``.
    """
    if exact < COUNT_FLOOR:
        return None
    return exact - exact % COUNT_STEP


def _published_counts(today: date) -> dict[str, int | None]:
    """Every count of the snapshot, by field name, already published."""
    in_window = Q(played_on__gt=today - timedelta(days=WINDOW_DAYS))
    counted = Match.objects.counted()
    application_model = cast("type[PartnerApplication]", get_application_model())
    # Two counts that could disagree come from one statement.
    exact: dict[str, int] = {
        **counted.aggregate(
            matches_total=Count("pk"),
            matches_last_30_days=Count("pk", filter=in_window),
        ),
        **RatingState.objects.filter(player__account__is_active=True).aggregate(
            players_rated_singles=Count(
                "pk", filter=Q(rating_format=OfficialRatingFormat.SINGLES)
            ),
            players_rated_doubles=Count(
                "pk", filter=Q(rating_format=OfficialRatingFormat.DOUBLES)
            ),
        ),
        **counted.filter(in_window, event__isnull=False).aggregate(
            events_active_last_30_days=Count("event", distinct=True),
            organizers_active_last_30_days=Count(
                "event__organizer",
                distinct=True,
                filter=Q(event__organizer__verified_at__isnull=False),
            ),
        ),
        "partner_applications_approved": application_model._default_manager.filter(
            approved_at__isnull=False,
            suspended_at__isnull=True,
            revoked_at__isnull=True,
            is_sandbox=False,
        ).count(),
    }
    return {name: published_count(count) for name, count in exact.items()}


def refresh_network_snapshot() -> None:
    """Replace the stored network stats with the published counts of now.

    Returns nothing and logs fixed text, so no exact count leaves it.
    Safe to run twice, or twice at once: each run replaces the one row.
    """
    now = timezone.now()
    # Replays serialize, so the latest row id is the last replay.
    replay = (
        RatingReplay.objects.order_by("-pk")
        .values("as_of", "config_version", "config_fingerprint")
        .first()
    )
    NetworkSnapshot.objects.update_or_create(
        pk=SNAPSHOT_PK,
        defaults={
            "generated_at": now,
            **_published_counts(now.date()),
            "last_replay_as_of": None if replay is None else replay["as_of"],
            "last_replay_config_version": (
                "" if replay is None else replay["config_version"]
            ),
            "last_replay_config_fingerprint": (
                "" if replay is None else replay["config_fingerprint"]
            ),
        },
    )
    logger.info("Network snapshot refreshed.")
