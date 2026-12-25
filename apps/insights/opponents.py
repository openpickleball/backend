"""The opponents a player meets most, by name (#783).

Only this and the highlights (#731) name other players. The records are
``apps.ratings.records.opponent_records()``, which counts as the
head-to-head operation does and applies the rule for hidden players
(ADR 0078, ADR 0139). The player was in every match counted, so no privacy
setting of an opponent is read (ADR 0097).

The minimum applies to an opponent's matches in singles and doubles
together. For hidden opponents it applies only to their merged item: used
on each of them, a merged item of 3 matches would mean one player with 3.
Nothing is stored, no rating is read, and nothing here is rating math (hard
rule 2).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.insights.personal import Shown, ShownState
from apps.players.models import Player
from apps.ratings.records import OpponentRecord, opponent_records

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Matches against an opponent, singles and doubles together, to list them.
FREQUENT_OPPONENTS_MINIMUM = 3
# Opponents listed by name. The merged item of hidden ones comes on top.
FREQUENT_OPPONENTS_LIMIT = 10


@dataclass(frozen=True, slots=True)
class FrequentOpponents:
    state: ShownState
    minimum: int
    needed: int
    opponents: list[OpponentRecord]


def _often_enough(record: OpponentRecord) -> bool:
    return record.record.overall.matches_played >= FREQUENT_OPPONENTS_MINIMUM


def frequent_opponents(account: "_User") -> FrequentOpponents:
    """``account``'s Player's records against the opponents they met most.

    The state goes by the matches against the opponent met most. Hidden
    opponents count toward it only once their merged item is listed:
    no new match can name a player while their Account is inactive, so
    ``needed`` never counts toward one. It is ready exactly when an opponent
    is listed. Two queries, however many matches and opponents. An Account
    with no Player gets the empty answer.
    """
    player = Player.objects.filter(account=account).first()
    records = [] if player is None else opponent_records(player, account)
    named = [record for record in records if record.code is not None]
    merged = [
        record for record in records if record.code is None and _often_enough(record)
    ]
    met = [record.record.overall.matches_played for record in named + merged]
    shown = Shown.of(max(met, default=0), FREQUENT_OPPONENTS_MINIMUM)
    return FrequentOpponents(
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        opponents=[
            *[record for record in named if _often_enough(record)][
                :FREQUENT_OPPONENTS_LIMIT
            ],
            *merged,
        ],
    )
