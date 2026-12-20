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

``send_day_changes`` also tells people of the holds. It is the only place
that schedules hold notices, once for the whole change: it compares which
open flags asked which match before and after. A confirmation adds a hold
too, so it uses the second pair as well.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Q

from apps.matches.models import (
    FlagReason,
    Match,
    asking_flag_q,
    open_duplicate_flags,
)
from apps.matches.notices import HoldAsk, schedule_hold_notices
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
    which count, and what the open flags ask of them."""

    counts: dict[int, tuple[Match, bool]]
    asks: frozenset[HoldAsk]


def _asks(match_pks: Iterable[int]) -> frozenset[HoldAsk]:
    """Each of the matches with each open flag that asks its side to vouch
    (``models.asking_flag_q``)."""
    pks = list(match_pks)
    return frozenset(
        HoldAsk(match_pk, flag_pk)
        for side, other in (("match", "duplicate_of"), ("duplicate_of", "match"))
        for match_pk, flag_pk in open_duplicate_flags()
        .filter(asking_flag_q(side, other), **{f"{side}__in": pks})
        .values_list(f"{side}_id", "pk")
    )


def day_before(matches: Iterable[Match], *, changing: Match | None = None) -> DayBefore:
    """Read before the change. ``changing`` is the match whose own status
    changes, when a flag may ask its side to vouch afterward: the caller
    sends that match's own signal, so it is not among the counts."""
    counts = counting(matches)
    return DayBefore(
        counts, _asks(counts if changing is None else (*counts, changing.pk))
    )


def send_day_changes(before: DayBefore, *, changed: Match | None = None) -> None:
    """``send_count_changes``, then the hold notices of the change: one for
    each match that a flag asks to vouch now and did not before.

    ``changed`` is the new match, or the one ``day_before`` got as
    ``changing``.
    """
    send_count_changes(before.counts)
    now = _asks(before.counts if changed is None else (*before.counts, changed.pk))
    schedule_hold_notices(now - before.asks)
