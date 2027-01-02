"""How the engine's published predictions turned out (issue #724).

The table is copied from the public ``openpickleball/evaluation``
repository: ``reports/initial-2026-11/technical-report.md``, section
"2. Calibration", at commit ``27c4916f2eaa916f274418b69de5faf6b94db70a``,
licensed CC BY 4.0. The values are as published: nothing here is
calculated, rounded, or filled in (hard rule 2). When a new evaluation is
published, replace the numbers, the limits, and the links by hand,
together. The answer links to the report as its source.

The limits are part of the answer. They are the evaluation's own, in plain
words, so an app can show them as they are.
"""

from dataclasses import dataclass
from typing import Final

from apps.matches.models import MatchFormat

_EVALUATION: Final = (
    "https://github.com/openpickleball/evaluation/blob/"
    "27c4916f2eaa916f274418b69de5faf6b94db70a"
)
REPORT_URL: Final = (
    f"{_EVALUATION}/reports/initial-2026-11/technical-report.md#2-calibration"
)
METHOD_URL: Final = f"{_EVALUATION}/writeup.md"

# A group with fewer matches than this is marked small.
SMALL_GROUP_MATCHES: Final = 20

MATCHES_COUNT: Final = 285
CLUBS_COUNT: Final = 1
FORMAT: Final = MatchFormat.DOUBLES
# The report's tuned configuration (fingerprint e0430f2abfbe59de) is not the
# parameter set production uses (OPEN_ENGINE_PARAMETER_SET). It was not v1,
# and it is not v2, whose predictions have no published result yet.
PRODUCTION_CONFIGURATION: Final = False

LIMITS: Final = (
    "These results cover matches at one club. They may not hold at other clubs.",
    "They cover doubles only. Singles has not been tested.",
    "They cover side-out scoring to 11 only. Rally scoring has not been tested.",
    "The engine settings were tuned for this test. They are not the settings "
    "OPEN uses now.",
    "They cover only matches where all four players had at least 5 earlier matches.",
    "The test was not registered in advance, and the ranges are likely too narrow.",
)


@dataclass(frozen=True, slots=True)
class PredictionGroup:
    """One row of the report's table: the matches with a similar chance."""

    chance_from: float
    chance_to: float
    predicted_chance: float
    win_rate: float
    win_rate_low: float
    win_rate_high: float
    matches_count: int

    @property
    def small(self) -> bool:
        return self.matches_count < SMALL_GROUP_MATCHES


# In the report's column order: the bin, the mean predicted, the observed win
# rate with its 95% interval, and the matches.
GROUPS: Final = (
    PredictionGroup(0.1, 0.2, 0.146, 0.200, 0.000, 0.600, 5),
    PredictionGroup(0.2, 0.3, 0.265, 0.231, 0.064, 0.407, 26),
    PredictionGroup(0.3, 0.4, 0.365, 0.311, 0.163, 0.450, 45),
    PredictionGroup(0.4, 0.5, 0.450, 0.450, 0.313, 0.575, 80),
    PredictionGroup(0.5, 0.6, 0.555, 0.531, 0.435, 0.656, 64),
    PredictionGroup(0.6, 0.7, 0.638, 0.644, 0.529, 0.783, 45),
    PredictionGroup(0.7, 0.8, 0.739, 0.800, 0.600, 0.947, 15),
    PredictionGroup(0.8, 0.9, 0.857, 1.000, 1.000, 1.000, 3),
    PredictionGroup(0.9, 1.0, 0.935, 1.000, 1.000, 1.000, 2),
)
