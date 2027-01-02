"""Made-up samples of what is open in the matches (#813)."""

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from apps.operations import match_records, services
from apps.operations.models import DailySample, Sample

_NONE_OPEN: Final[Mapping[tuple[str, str], float]] = dict.fromkeys(
    [
        *((name, "") for name in ("open_disputes", "oldest_dispute_age")),
        *((name, "") for name in ("held_matches", "oldest_hold_age")),
        *((name, "") for name in ("open_void_disputes", "oldest_void_dispute_age")),
        *(("bulk_voids_open", label) for label in match_records.OPEN_RUNS),
        *(("matches_by_state", label) for label in match_records.OTHER_STATES),
    ],
    0.0,
)


def store_no_matches(
    at: datetime, values: Mapping[tuple[str, str], float] | None = None
) -> None:
    """The samples of a time at which nothing was open, but for ``values``, by
    metric and label."""
    Sample.objects.bulk_create(
        Sample(metric=metric, label=label, at=at, value=value)
        for (metric, label), value in {**_NONE_OPEN, **(values or {})}.items()
    )


def store_no_confirmed_match(at: datetime) -> None:
    """The row of the newest day that the dashboard shows, on which no match was
    confirmed. That day is not yesterday until 01:10 UTC."""
    zeros = dict.fromkeys(("minimum", "average", "maximum", "last", "total"), 0)
    DailySample.objects.create(
        metric="match_confirm_times",
        label=match_records.CONFIRM_LABELS[0],
        day=services.last_shown_day(at),
        samples=1,
        **zeros,
    )
