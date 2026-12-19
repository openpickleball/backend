"""Network stats: rounded counts across all of OPEN (#580, ADR 0143)."""

from apps.network.models import COUNT_FLOOR, COUNT_STEP


def published_count(exact: int) -> int | None:
    """What OPEN publishes for ``exact``: the one place with the rule.

    None under ``COUNT_FLOOR``, a true zero included; otherwise rounded
    down to a multiple of ``COUNT_STEP``.
    """
    if exact < COUNT_FLOOR:
        return None
    return exact - exact % COUNT_STEP
