"""Times as counts in fixed ranges (#820, ADR 0165, OD30).

Two percentiles cannot be combined, but counts can be added up. So a call
adds one to the range its time falls in, and a page works p50 and p95 out
from the ranges. The result is an estimate: a page says "about".

The ranges here are those of a response time. A time of another kind passes
its own ``bounds`` to each function (#812).
"""

from collections.abc import Mapping, Sequence
from typing import Final

# The upper end of each range, in milliseconds. A longer time is "over".
BOUNDS: Final = (50, 100, 200, 400, 800, 1500, 3000, 6000, 12000, 25000)


def _to(bound: int) -> str:
    return f"to_{bound}ms"


def _over(bounds: Sequence[int]) -> str:
    return f"over_{bounds[-1]}ms"


def labels(bounds: Sequence[int]) -> tuple[str, ...]:
    """The name of each range, the shortest first."""
    return (*(_to(bound) for bound in bounds), _over(bounds))


LABELS: Final[tuple[str, ...]] = labels(BOUNDS)


def label_for(seconds: float, bounds: Sequence[int] = BOUNDS) -> str:
    """The range that holds a time."""
    for bound in bounds:
        if seconds * 1000 <= bound:
            return _to(bound)
    return _over(bounds)


def percentile_at_most(
    counts: Mapping[str, float], share: float, bounds: Sequence[int] = BOUNDS
) -> float | None:
    """The end of the range that holds the percentile, in seconds.

    Unlike ``percentile``, it does not change with the number of calls in
    each range, so it says nothing about how many there were (OD32). The last
    range has no end, so its start is the answer there.
    """
    left = share * sum(counts.get(label, 0) for label in labels(bounds))
    if not left:
        return None
    for bound in bounds:
        left -= counts.get(_to(bound), 0)
        # A sum of whole numbers and a share, so allow for rounding.
        if left <= 1e-9:
            return bound / 1000
    return bounds[-1] / 1000


def percentile(
    counts: Mapping[str, float], share: float, bounds: Sequence[int] = BOUNDS
) -> float | None:
    """About how many seconds ``share`` of the calls took at most.

    ``counts`` has the number of calls by label. The calls of a range count
    as spread evenly over it. The last range has no end, so its start is the
    answer there. None without any call.
    """
    left = share * sum(counts.get(label, 0) for label in labels(bounds))
    if not left:
        return None
    start = 0
    for bound in bounds:
        count = counts.get(_to(bound), 0)
        if count and left <= count:
            return (start + (bound - start) * left / count) / 1000
        left -= count
        start = bound
    return start / 1000
