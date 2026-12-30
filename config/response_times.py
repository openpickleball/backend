"""Response times as counts in fixed ranges (#820, ADR 0165, OD30).

Two percentiles cannot be combined, but counts can be added up. So a call
adds one to the range its time falls in, and a page works p50 and p95 out
from the ranges. The result is an estimate: a page says "about".
"""

from collections.abc import Mapping
from typing import Final

# The upper end of each range, in milliseconds. A longer time is "over".
BOUNDS: Final = (50, 100, 200, 400, 800, 1500, 3000, 6000, 12000, 25000)
OVER: Final = f"over_{BOUNDS[-1]}ms"
LABELS: Final[tuple[str, ...]] = (*(f"to_{bound}ms" for bound in BOUNDS), OVER)


def label_for(seconds: float) -> str:
    """The range that holds a time."""
    for bound in BOUNDS:
        if seconds * 1000 <= bound:
            return f"to_{bound}ms"
    return OVER


def percentile_at_most(counts: Mapping[str, float], share: float) -> float | None:
    """The end of the range that holds the percentile, in seconds.

    Unlike ``percentile``, it does not change with the number of calls in
    each range, so it says nothing about how many there were (OD32). The last
    range has no end, so its start is the answer there.
    """
    left = share * sum(counts.get(label, 0) for label in LABELS)
    if not left:
        return None
    for bound in BOUNDS:
        left -= counts.get(f"to_{bound}ms", 0)
        # A sum of whole numbers and a share, so allow for rounding.
        if left <= 1e-9:
            return bound / 1000
    return BOUNDS[-1] / 1000


def percentile(counts: Mapping[str, float], share: float) -> float | None:
    """About how many seconds ``share`` of the calls took at most.

    ``counts`` has the number of calls by label. The calls of a range count
    as spread evenly over it. The last range has no end, so its start is the
    answer there. None without any call.
    """
    left = share * sum(counts.get(label, 0) for label in LABELS)
    if not left:
        return None
    start = 0
    for bound in BOUNDS:
        count = counts.get(f"to_{bound}ms", 0)
        if count and left <= count:
            return (start + (bound - start) * left / count) / 1000
        left -= count
        start = bound
    return start / 1000
