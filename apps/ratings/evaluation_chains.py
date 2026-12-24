"""The counts of correction chains in the evaluation export (#789, ADR 0157).

METHOD.md of ``openpickleball/evaluation``, section 2, defines them. A
chain starts at a match that corrects none and holds every correction that
follows from it. It is one played match, so it counts once, with the state
of its last match. It is in a window when any of its matches is dated in it.

Only numbers leave this module: no code, date, or id of a match. A chain in
which a player removed for being under 13 played any match is in no count.
``window_counts_json`` writes the file in the evaluation's format 1.
"""

import datetime
import json
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from django.db.models import BooleanField, ExpressionWrapper, Q, QuerySet

from apps.audit.models import AuditAction, AuditEvent
from apps.matches.models import (
    ConfirmationDecision,
    Match,
    MatchConfirmation,
    MatchParticipant,
    MatchStatus,
)
from apps.matches.permissions import ORGANIZER_VOID_RULE
from apps.matches.workflow import (
    REVOCATION_VOID_RULE,
    held_condition,
    overdue_matches,
)

COUNTS_FORMAT = 1


@dataclass(frozen=True)
class Window:
    """The first and the last day of a window, both in it."""

    start: datetime.date
    stop: datetime.date

    def holds(self, day: datetime.date) -> bool:
        return self.start <= day <= self.stop


@dataclass(frozen=True)
class ChainCounts:
    """The chains of one window, by the state of their last match.

    ``unconfirmed`` is by state, by ``user`` or ``app`` as the submitter of
    the first match, and by whether that match has an Event. ``overdue`` is
    a number of matches, not chains.
    """

    unconfirmed: Mapping[tuple[str, str, bool], int]
    corrected: int
    disputed: Mapping[str, int]
    withheld: Mapping[str, int]
    overdue: int


@dataclass(frozen=True)
class _Link:
    """One match of a chain."""

    pk: int
    played_on: datetime.date
    status: str
    has_event: bool
    by_application: bool


def count_window_chains(
    window: Window,
    *,
    now: datetime.datetime,
    removed_accounts: Collection[int],
) -> ChainCounts:
    """Count the chains of ``window``. Writes nothing.

    ``removed_accounts`` are the Accounts removed for being under 13, and
    ``now`` the moment of the export, which decides what is overdue. Run it
    in the export's transaction, so every read sees the same data.
    """
    removed = set(
        MatchParticipant.objects.filter(
            player__account_id__in=removed_accounts
        ).values_list("match_id", flat=True)
    )
    chains = [
        chain
        for chain in _chains()
        if any(window.holds(link.played_on) for link in chain)
        and removed.isdisjoint(link.pk for link in chain)
    ]
    counted = set(Match.objects.counted().values_list("pk", flat=True))
    out = [chain for chain in chains if chain[-1].pk not in counted]
    states = _states([chain[-1] for chain in out])
    out_pks = [link.pk for chain in out for link in chain]
    confirmed = _confirmed_once(out_pks)
    disputed = set(
        MatchConfirmation.objects.filter(
            match_id__in=out_pks, decision=ConfirmationDecision.DISPUTE
        ).values_list("match_id", flat=True)
    )

    unconfirmed_chains: Counter[tuple[str, str, bool]] = Counter()
    withheld_chains: Counter[str] = Counter()
    disputed_chains: Counter[str] = Counter()
    for chain in out:
        first, state = chain[0], states[chain[-1].pk]
        if any(
            link.status == MatchStatus.CONFIRMED or link.pk in confirmed
            for link in chain
        ):
            withheld_chains[state] += 1
        else:
            via = "app" if first.by_application else "user"
            unconfirmed_chains[state, via, first.has_event] += 1
        if any(link.pk in disputed for link in chain):
            disputed_chains[state] += 1

    in_window = {
        link.pk for chain in chains for link in chain if window.holds(link.played_on)
    }
    return ChainCounts(
        unconfirmed=dict(unconfirmed_chains),
        corrected=sum(len(chain) > 1 and chain[-1].pk in counted for chain in chains),
        disputed=dict(disputed_chains),
        withheld=dict(withheld_chains),
        overdue=len(in_window & overdue_matches(now)),
    )


def _chains() -> list[list[_Link]]:
    """Every correction chain, first match first."""
    first: list[_Link] = []
    correction: dict[int, _Link] = {}
    for (
        pk,
        corrects,
        played_on,
        status,
        event_id,
        application_id,
    ) in Match.objects.order_by("pk").values_list(
        "pk",
        "corrects_id",
        "played_on",
        "status",
        "event_id",
        "submitted_by_application_id",
    ):
        link = _Link(
            pk=pk,
            played_on=played_on,
            status=status,
            has_event=event_id is not None,
            by_application=application_id is not None,
        )
        if corrects is None:
            first.append(link)
        else:
            # One at most: ``corrects`` is one to one.
            correction[corrects] = link
    chains = []
    for link in first:
        chain = [link]
        while (following := correction.get(chain[-1].pk)) is not None:
            chain.append(following)
        chains.append(chain)
    return chains


def _match_events(pks: Iterable[int]) -> QuerySet[AuditEvent]:
    return AuditEvent.objects.filter(
        target_content_type__app_label=Match._meta.app_label,
        target_content_type__model=Match._meta.model_name,
        target_object_id__in=[str(pk) for pk in pks],
    )


def _confirmed_once(pks: Iterable[int]) -> set[int]:
    """The matches an Audit Event says were confirmed before or after it."""
    confirmed = MatchStatus.CONFIRMED.value
    return {
        int(pk)
        for pk in _match_events(pks)
        .filter(Q(before__status=confirmed) | Q(after__status=confirmed))
        .values_list("target_object_id", flat=True)
    }


def _states(last: Collection[_Link]) -> dict[int, str]:
    """The state of each last match, none of which counts."""
    held = set(
        Match.objects.filter(
            held_condition(), pk__in=[link.pk for link in last]
        ).values_list("pk", flat=True)
    )
    causes = _void_causes(
        [link.pk for link in last if link.status == MatchStatus.VOIDED]
    )
    states = {}
    for link in last:
        if link.pk in held:
            states[link.pk] = "held_duplicate"
        elif link.status == MatchStatus.VOIDED:
            states[link.pk] = causes.get(link.pk, "voided_other")
        else:
            states[link.pk] = str(link.status)
    return states


def _void_causes(pks: Collection[int]) -> dict[int, str]:
    """Why each voided match was voided, by the event that voided it."""
    rows = (
        _match_events(pks)
        .filter(after__status=MatchStatus.VOIDED.value)
        # Never the reason's text, only whether there is one.
        .annotate(
            has_reason=ExpressionWrapper(~Q(reason=""), output_field=BooleanField())
        )
        # The latest by row order, as in ``dispute_started_at``.
        .order_by("pk")
        .values_list(
            "target_object_id",
            "action",
            "after__rule",
            "actor_application_id",
            "has_reason",
        )
    )
    return {
        int(pk): _void_cause(
            action, rule, by_application=application is not None, has_reason=has_reason
        )
        for pk, action, rule, application, has_reason in rows
    }


def _void_cause(
    action: str, rule: object, *, by_application: bool, has_reason: bool
) -> str:
    match action, rule:
        case AuditAction.MATCH_EXPIRE, "duplicate_hold":
            return "duplicate_voided"
        case AuditAction.MATCH_EXPIRE, "dispute":
            return "dispute_expired"
        case AuditAction.DISPUTE_OUTCOME, _:
            # Only an Event's Organizer or the sending application settles one.
            return "organizer_voided"
        case AuditAction.MATCH_VOID, _ if by_application or rule == ORGANIZER_VOID_RULE:
            return "organizer_voided"
        case AuditAction.MATCH_VOID, _ if rule == REVOCATION_VOID_RULE:
            return "moderator_voided"
        case AuditAction.MATCH_VOID, None:
            # ``void_match`` by a member takes no reason, and a moderator's
            # bulk void always has one.
            return "moderator_voided" if has_reason else "organizer_voided"
    return "voided_other"


def window_counts_json(
    counts: ChainCounts,
    *,
    window: Window,
    exported_at: datetime.datetime,
    matches_sha256: str,
    expiry_runs: Iterable[datetime.datetime],
) -> str:
    """The text of ``window_counts.json``. Every key is written out here.

    ``withheld_sha256`` is null: the export writes no ``withheld.csv``, only
    ``withheld_window_chains`` (answer 19 B of the privacy review).
    """

    def moment(value: datetime.datetime) -> str:
        return value.astimezone(datetime.UTC).isoformat()

    def by_state(chains: Mapping[str, int]) -> list[dict[str, object]]:
        return [
            {"state": state, "chains": number}
            for state, number in sorted(chains.items())
        ]

    return (
        json.dumps(
            {
                "format": COUNTS_FORMAT,
                "exported_at": moment(exported_at),
                "matches_sha256": matches_sha256,
                "withheld_sha256": None,
                "window_start": window.start.isoformat(),
                "stopping_date": window.stop.isoformat(),
                "unconfirmed_window_matches": [
                    {
                        "state": state,
                        "submitted_via": via,
                        "has_event": has_event,
                        "chains": number,
                    }
                    for (state, via, has_event), number in sorted(
                        counts.unconfirmed.items()
                    )
                ],
                "corrected_window_chains": counts.corrected,
                "disputed_window_chains": by_state(counts.disputed),
                "withheld_window_chains": by_state(counts.withheld),
                "expiry_runs": [moment(run) for run in sorted(expiry_runs)],
                "overdue_window_matches": counts.overdue,
            },
            indent=2,
        )
        + "\n"
    )
