"""Rating percentiles (issue #57, ADR 0109).

A percentile is a stat, not a rating: the share of the other players in
a format's population whose stored rating is strictly lower, a whole
number from 0 to 100: 100 only when the rating is above every other
player's in the population, 0 when no other rating is lower. Equal
ratings get the same value. Only the two official ratings, singles and
doubles (ADR 0103), have one; a category format never does. Stored
ratings are only counted and compared exactly, never computed, adjusted,
or rounded (hard rule 2), and the share is integer math, so it has no
rounding error.

The population is ``percentile_population()``: the ranking candidates
(``ranking_candidates()``, the one eligibility function, which reads the
ranking setting and no age; a player aged 13 to 17 is not in it while
that setting is locked private before 18) whose rating is not
provisional. It has no area. A format with fewer than
``PERCENTILE_MINIMUM_POPULATION`` players stores no percentile.

``RatingPercentile`` rows are written only here:
``refresh_percentiles()`` (the beat task, every 15 minutes) stores the
values and deletes the rows of players who left a population, and
``delete_percentiles_for_player()`` deletes one Player's rows for
Account deletion (``apps.accounts.deletion.delete_account``, which the
under-13 removal runs too). The refresh writes only what changed and
clears the lookup's ``PERCENTILES_SCOPE`` after commit only when
something did. The lookup
shows a stored value only while the player is in the population now
(``with_shown_percentile()``), so a player who leaves loses it at once,
while other players' values move at the next refresh.

No response holds a position, a rank, or the exact size of this population
(ADR 0074 decision 1). The community rating spread counts it in rounded
numbers (ADR 0153, #723). The community ratings by age and by division
count the players in it who also show that detail, and give only size
ranges and rounded statistics (#733). The group standing (ADR 0168) asks only
whether the player who reads it is in it. The public network stats hold a
rounded count of all rated players, a wider population (ADR 0143). Logs hold
counts only, never a player.
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import Final

from django.db import connection, transaction
from django.db.models import (
    Case,
    Exists,
    F,
    OuterRef,
    PositiveSmallIntegerField,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.expressions import Window
from django.db.models.functions import Rank
from django.utils import timezone

from apps.matches.models import OfficialRatingFormat
from apps.players.models import Player
from apps.ratings.cache import PERCENTILES_SCOPE, invalidate_on_commit
from apps.ratings.models import RatingPercentile, RatingState
from apps.ratings.rankings import ranking_candidates

logger = logging.getLogger(__name__)

# The smallest population that stores percentiles (#729): among a handful of
# players a value says little and comes close to naming a rank. Not the area
# ranking minimum, which guards a list of the players in one area.
PERCENTILE_MINIMUM_POPULATION: Final = 20
# The lookup annotation's name on a RatingState.
SHOWN_PERCENTILE: Final = "shown_percentile"
# A fixed Postgres advisory lock key (signed 64 bits) that serializes
# refreshes. Taken from a digest so it shares no value with the match
# locks, whose keys are digests of other payloads.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:ratings:percentile-refresh").digest()[:8],
    "big",
    signed=True,
)


@dataclass(frozen=True)
class PercentileRefresh:
    """One refresh's counts: values stored after it, written, and deleted."""

    stored: int
    changed: int
    removed: int


def percentile_population(
    rating_format: OfficialRatingFormat | str,
) -> QuerySet[RatingState]:
    """The ratings a percentile in ``rating_format`` counts.

    The ranking candidates (``ranking_candidates``), whose rating is not
    provisional: replayed, with no live update since (the SQL form of
    ``RatingState.provisional``). A category format raises ``ValueError``.
    """
    return ranking_candidates(rating_format).filter(
        calculated_as_of__isnull=False, live_updates_since_recalculation=0
    )


def _computed(rating_format: OfficialRatingFormat) -> dict[int, int]:
    """Each population player's percentile in ``rating_format``, by row id.

    ``RANK()`` over the rating, lowest first, minus one, is how many
    ratings are strictly lower. Reads only the player id and the rank, so
    no encrypted field is loaded. Empty under the minimum population.
    """
    rows = list(
        percentile_population(rating_format)
        .annotate(rank=Window(Rank(), order_by=F("rating").asc()))
        .values_list("player_id", "rank")
    )
    size = len(rows)
    if size < PERCENTILE_MINIMUM_POPULATION:
        return {}
    return {player_id: ((rank - 1) * 100) // (size - 1) for player_id, rank in rows}


def _lock() -> None:
    """Hold the refresh lock until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])


def _hold_players(player_ids: list[int]) -> set[int]:
    """Hold each Player ``FOR KEY SHARE``, by row id; return those found.

    Raw SQL, since Django has no key share mode. The lock is the one a
    new row's foreign key check takes, so the upsert after it never waits
    for a Player, and it does not block ``apply_rating()``'s
    ``FOR NO KEY UPDATE``.
    """
    if not player_ids:
        return set()
    table = connection.ops.quote_name(Player._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT "id" FROM {table} WHERE "id" = ANY(%s) '  # noqa: S608 - table name from the model, the list is a parameter
            'ORDER BY "id" FOR KEY SHARE',
            [sorted(player_ids)],
        )
        return {row[0] for row in cursor.fetchall()}


def _delete_rows(rows: QuerySet[RatingPercentile]) -> list[int]:
    """Lock ``rows`` by row id, then delete them; return the ids deleted.

    One ``SELECT ... ORDER BY id FOR UPDATE`` before the ``DELETE``, so
    every path that deletes percentile rows takes them in the same order
    and two deletes of one player's rows never wait on each other.
    """
    pks = [row.pk for row in rows.order_by("pk").select_for_update().only("pk")]
    if pks:
        RatingPercentile.objects.filter(pk__in=pks).delete()
    return pks


def _in_population_now() -> Q:
    """A ``RatingPercentile`` row whose player is in its format's population."""
    condition = Q(pk__in=[])
    for rating_format in OfficialRatingFormat:
        condition |= Q(
            Q(rating_format=rating_format),
            Exists(
                percentile_population(rating_format).filter(player=OuterRef("player"))
            ),
        )
    return condition


def refresh_percentiles() -> PercentileRefresh:
    """Store every population player's percentile; delete the others.

    In one transaction, under a transaction advisory lock, so two
    refreshes never interleave. Writes only the values that changed (an
    upsert) and deletes the rows of players no longer in a population, or
    in a format under the minimum, together with every row whose player
    is no longer in the population when it writes: Account deletion can
    commit while the refresh waits for that Player's lock, and the refresh
    then writes the row anyway. When it wrote or deleted anything, it
    clears ``PERCENTILES_SCOPE`` after commit. Logs counts only.

    Lock order: the advisory lock; then every Player with a changed or
    new row ``FOR KEY SHARE``, by row id, before any write, so the upsert
    never holds a percentile row while it waits for a Player (Account
    deletion locks the Player ``FOR UPDATE`` and then that Player's rows,
    and the two would wait on each other); then the upserted rows; then,
    in one statement, every row it deletes ``FOR UPDATE`` by row id
    (``_delete_rows``). The upsert only touches rows of Players the
    refresh holds ``FOR KEY SHARE``, which deletion cannot hold ``FOR
    UPDATE`` at the same time. The deletes take no Player lock: they may
    lock rows of a Player whose lock deletion holds, and deletion then
    waits on them. That is safe because both sides lock percentile rows
    in row id order, and neither needs the other's Player lock after it
    starts on those rows, so they cannot wait on each other.
    """
    with transaction.atomic():
        _lock()
        wanted: dict[tuple[int, str], int] = {}
        for rating_format in OfficialRatingFormat:
            for player_id, value in _computed(rating_format).items():
                wanted[(player_id, rating_format.value)] = value
        stored = {
            (player_id, rating_format): (pk, value)
            for pk, player_id, rating_format, value in (
                RatingPercentile.objects.values_list(
                    "pk", "player_id", "rating_format", "percentile"
                )
            )
        }
        now = timezone.now()
        changed = [
            RatingPercentile(
                player_id=player_id,
                rating_format=rating_format,
                percentile=value,
                refreshed_at=now,
            )
            for (player_id, rating_format), value in sorted(wanted.items())
            if (player_id, rating_format) not in stored
            or stored[(player_id, rating_format)][1] != value
        ]
        removed = sorted(pk for key, (pk, _) in stored.items() if key not in wanted)
        # Before any write (see the lock order above). A Player gone by now
        # gets no row.
        found = _hold_players(sorted({row.player_id for row in changed}))
        changed = [row for row in changed if row.player_id in found]
        if changed:
            RatingPercentile.objects.bulk_create(
                changed,
                update_conflicts=True,
                unique_fields=["player", "rating_format"],
                update_fields=["percentile", "refreshed_at"],
            )
        deleted = set(
            _delete_rows(
                RatingPercentile.objects.filter(
                    Q(pk__in=removed) | ~_in_population_now()
                )
            )
        )
        if changed or deleted:
            invalidate_on_commit(PERCENTILES_SCOPE)
        # Counted, not derived from ``wanted``: Account deletion can commit
        # meanwhile and remove rows the refresh left unchanged.
        kept = RatingPercentile.objects.count()
    outcome = PercentileRefresh(
        stored=kept,
        changed=len(changed),
        removed=len(deleted),
    )
    logger.info(
        "Rating percentiles refreshed: %s stored, %s changed, %s removed.",
        outcome.stored,
        outcome.changed,
        outcome.removed,
    )
    return outcome


def delete_percentiles_for_player(player_id: int) -> None:
    """Delete one Player's stored percentiles (Account deletion, #57).

    The caller holds the Player row ``FOR UPDATE``, so a refresh that
    would write this Player's rows waits for it in its Player lock, before
    any write, and its final delete then removes what it wrote. The rows
    are locked by row id first (``_delete_rows``), the order the refresh's
    deletes use. Other players' values move at the next refresh. No cache
    clear: the deleted Player's lookup is a 404 once the Account is
    inactive.
    """
    _delete_rows(RatingPercentile.objects.filter(player_id=player_id))


def with_shown_percentile(states: QuerySet[RatingState]) -> QuerySet[RatingState]:
    """``states``, each with the percentile the lookup shows for it.

    Annotated as ``shown_percentile``: the stored value, only for an
    official format and only while that state is in the format's
    population now (checked live in the same query, through
    ``percentile_population``), else None. So a player who leaves the
    population (leaves rankings, turns provisional, loses established)
    gets None at once, before the next refresh deletes the row.
    """
    stored = RatingPercentile.objects.filter(
        player=OuterRef("player"), rating_format=OuterRef("rating_format")
    ).values("percentile")[:1]
    return states.annotate(
        **{
            SHOWN_PERCENTILE: Case(
                *(
                    When(
                        Q(rating_format=rating_format)
                        & Exists(
                            percentile_population(rating_format).filter(
                                pk=OuterRef("pk")
                            )
                        ),
                        then=Subquery(stored),
                    )
                    for rating_format in OfficialRatingFormat
                ),
                default=Value(None),
                output_field=PositiveSmallIntegerField(null=True),
            )
        }
    )
