"""The reliability level sent with every rating (issue #488, ADR 0110).

A reliability level is a plain label for a rating's reliability, so
every app shows the same words for the same value. There are three
levels: new below 30, building from 30, and reliable from 60, but only
once the engine labels the rating established. A rating that is not
established is never reliable.

The backend only labels the reliability and the established flag the
engine gave and the backend stored. It never computes or rounds
reliability itself (hard rule 2). The stored value is compared exactly,
so 59.6 is building.

A match counts for a peak rating only when it left the player with a
reliability of ``RELIABLE_FROM`` or more (``apps.ratings.peaks``, issue
#866, ADR 0079).
"""

from enum import StrEnum
from typing import Final

# The lowest stored reliability for each level above new. RELIABLE_FROM is the
# minimum for a peak rating too, so changing it changes peaks.
BUILDING_FROM: Final = 30.0
RELIABLE_FROM: Final = 60.0


class ReliabilityLevel(StrEnum):
    """The label for a rating's OPEN-earned reliability."""

    NEW = "new"
    BUILDING = "building"
    RELIABLE = "reliable"


def reliability_level(reliability: float, *, established: bool) -> ReliabilityLevel:
    """The level for one rating's stored ``reliability`` and ``established``.

    Reliable needs both a reliability of at least ``RELIABLE_FROM`` and an
    established rating. The value is compared as stored, never rounded.
    """
    if reliability >= RELIABLE_FROM and established:
        return ReliabilityLevel.RELIABLE
    if reliability >= BUILDING_FROM:
        return ReliabilityLevel.BUILDING
    return ReliabilityLevel.NEW
