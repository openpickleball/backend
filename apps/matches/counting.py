"""Which matches count before and after a change, and the signals for it.

A change to one match can change whether another one counts, through an
open ``possible_duplicate`` flag (the hold rule, ``models.holding_flag_q``).
Two sets of matches can change:

- A change of status that voids nothing reaches the matches a flag links to
  the changed one: read ``counting(linked(match))`` before it, and call
  ``send_count_changes`` with it after.
- A change that voids, adds, or moves a match can also give a player report
  a twin, or take its last one (``models.told_again_q``). The report's own
  flags then stop or start to hold a third match. So read ``day_before`` of
  every live match with the same teams and date before it, and call
  ``send_day_changes`` after.

Both under the lineup lock. ``workflow`` and ``services`` use them.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Q

from apps.matches.models import FlagReason, Match, MatchStatus, told_again_q
from apps.matches.notices import schedule_wake_notices
from apps.matches.signals import MatchChange, match_changed


def linked(match: Match) -> list[Match]:
    """Other matches an open possible duplicate flag links to ``match``.

    Each Q names one flag row, so the reason and the open check apply to
    the same flag. A resolved flag holds nothing (``counted()``).
    """
    return list(
        Match.objects.filter(
            Q(
                flags__duplicate_of=match,
                flags__reason=FlagReason.POSSIBLE_DUPLICATE,
                flags__resolved_at__isnull=True,
            )
            | Q(
                duplicate_flags__match=match,
                duplicate_flags__reason=FlagReason.POSSIBLE_DUPLICATE,
                duplicate_flags__resolved_at__isnull=True,
            )
        )
        .exclude(pk=match.pk)
        .distinct()
        .order_by("pk")
    )


def counting(matches: Iterable[Match]) -> dict[int, tuple[Match, bool]]:
    return {match.pk: (match, match.is_counted()) for match in matches}


def send_count_changes(before: dict[int, tuple[Match, bool]]) -> None:
    """Send hold or release for each match whose counting changed."""
    for match, counted_before in before.values():
        counted_now = match.is_counted()
        if counted_before == counted_now:
            continue
        match_changed.send(
            sender=Match,
            match=match,
            change=MatchChange.HOLD if counted_before else MatchChange.RELEASE,
            earliest_date=match.played_on,
        )


@dataclass(frozen=True)
class DayBefore:
    """The live matches of one or two lineups and dates before a change:
    which count, and which are player reports told again."""

    counts: dict[int, tuple[Match, bool]]
    told_again: frozenset[int]


def day_before(matches: Iterable[Match]) -> DayBefore:
    counts = counting(matches)
    return DayBefore(
        counts,
        frozenset(
            Match.objects.filter(told_again_q(), pk__in=counts).values_list(
                "pk", flat=True
            )
        ),
    )


def send_day_changes(before: DayBefore) -> None:
    """``send_count_changes``, then the hold notices of each report whose
    last twin went away: its own flags hold again from now on."""
    send_count_changes(before.counts)
    if not before.told_again:
        return
    for report in (
        Match.objects.filter(~told_again_q(), pk__in=before.told_again)
        .exclude(status=MatchStatus.VOIDED)
        .order_by("pk")
    ):
        schedule_wake_notices(report)
