"""Why a match moved the signed-in player's rating, in words (#501, ADR 0166).

``own_match_change()`` gives ``get_match`` the viewer's own change for the
match and one short text about it. Both come from one read of the match's
stored update, so a replay that commits in between cannot make them
disagree. The owner chose the wording: change it only with a new decision.

The text says which way the rating moved and what decided it: the team's
share of the points against the share the engine expected. It never says why
the change has its size, because OPEN does not store how much the match
counted or how sure the engine was, and may not work it out (hard rule 2).
The sentence that can be added at the end is a general rule, not the reason
for this change.

The sentences are true for a parameter set where only the share of points
moves a rating (``win_weight`` 0), and where self-reported matches weigh
least and repeats of them less each time. ``test_explanations.py`` pins both.

Never put another player, their values, or a doubles category in the text.
When another player's ratings are hidden from the viewer, the expected share
would let them work one out, so the text only says that OPEN can't explain
the change. The viewer still gets their own number.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Final

from django.db.models import Q

from apps.matches.models import Match, MatchFormat, MatchType
from apps.players.models import Player
from apps.ratings.display import two_decimals
from apps.ratings.match_changes import MatchRatingChange, viewer_rating_changes
from apps.ratings.own_matches import StoredMatch, own_stored_matches
from apps.ratings.reliability import BUILDING_FROM
from apps.ratings.stats import Outcome

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

CANNOT_EXPLAIN: Final = "We can't explain this change."
NO_CHANGE: Final = "We don't have a rating change to show for this match."

SHARE: Final = "{team} won {actual}% of the points."
WON_WITH: Final = "{team} won the match with {actual}% of the points."
LOST_WITH: Final = "{team} lost the match with {actual}% of the points."
EXPECTED: Final = "From the ratings before the match, OPEN expected about {expected}%."
AS_EXPECTED: Final = (
    "{team} won {actual}% of the points, about what OPEN expected from the "
    "ratings before the match. Your rating barely changed."
)

STAYED: Final = "Your rating stayed the same."
WENT_UP_LITTLE: Final = "Your rating went up, by less than 0.01."
WENT_DOWN_LITTLE: Final = "Your rating went down, by less than 0.01."
LOST_AND_UP: Final = (
    "Ratings follow the share of points, not who wins, so your rating went up."
)
WON_AND_DOWN: Final = (
    "Ratings follow the share of points, not who wins, so your rating went down."
)
BETTER: Final = "You did better than expected, so your rating went up."
LESS_WELL: Final = "You did less well than expected, so your rating went down."

NEW_PLAYER: Final = (
    "Ratings move more while OPEN is still getting to know a player, and less "
    "as they play more."
)
SELF_REPORTED: Final = (
    "Matches that players report themselves move ratings less than league or "
    "tournament matches. When the same two teams report several within 90 "
    "days, each one counts less than the one before."
)
PROVISIONAL: Final = "This can still change when OPEN next recalculates ratings."


@dataclass(frozen=True, slots=True)
class OwnMatchChange:
    """The viewer's own change for one match and the text about it.

    ``explanation`` is None exactly when the match does not count now.
    ``change`` is None then too, and when none is stored.
    """

    change: MatchRatingChange | None
    explanation: str | None


def own_match_change(player: Player, viewer: "_User", match: Match) -> OwnMatchChange:
    """``player``'s change for ``match`` and why, for ``viewer``.

    ``player`` is ``viewer``'s own Player, and played in the match.
    """
    match_format = MatchFormat(match.format)
    found = own_stored_matches(player, viewer, match_format, Q(match=match.pk))
    code = str(player.public_code)
    for stored in found.matches:
        own = stored.players.get(code)
        if own is None:
            return OwnMatchChange(change=None, explanation=NO_CHANGE)
        return OwnMatchChange(
            change=MatchRatingChange(
                delta=own["delta"], provisional=stored.provisional
            ),
            explanation=explain(
                stored,
                code=code,
                match_format=match_format,
                match_type=match.match_type,
            ),
        )
    if not found.left_out:
        return OwnMatchChange(change=None, explanation=None)
    # It counts, but another player's ratings are hidden or nothing is
    # stored. Only the viewer's own number can be shown.
    change = viewer_rating_changes(viewer, [match.pk]).get(match.pk)
    return OwnMatchChange(
        change=change, explanation=NO_CHANGE if change is None else CANNOT_EXPLAIN
    )


def explain(
    stored: StoredMatch, *, code: str, match_format: MatchFormat, match_type: str
) -> str:
    """Why ``stored`` moved the rating of the player with ``code``.

    ``stored`` is from that player's side, with every player's ratings shown
    to the reader.
    """
    own = stored.players[code]
    text = _reason(
        stored,
        own["delta"],
        team="You" if match_format == MatchFormat.SINGLES else "Your team",
    )
    if text is None:
        return CANNOT_EXPLAIN
    if own["reliability_after"] < BUILDING_FROM:
        return f"{text} {NEW_PLAYER}"
    if match_type == MatchType.SELF_REPORTED:
        return f"{text} {SELF_REPORTED}"
    if stored.provisional:
        return f"{text} {PROVISIONAL}"
    return text


def _reason(stored: StoredMatch, delta: float, *, team: str) -> str | None:
    """What moved the rating by ``delta``, or None when the shares do not
    say so, which cannot happen while only they move a rating."""
    actual = _whole_percent(stored.actual_share)
    expected = _whole_percent(stored.expected_share)
    if actual == expected:
        return AS_EXPECTED.format(team=team, actual=actual)
    did_better = stored.actual_share > stored.expected_share
    if delta != 0 and (delta > 0) != did_better:
        return None
    won_and_down = stored.result == Outcome.WIN and delta < 0
    lost_and_up = stored.result == Outcome.LOSS and delta > 0
    if won_and_down:
        opening = WON_WITH
    elif lost_and_up:
        opening = LOST_WITH
    else:
        opening = SHARE
    if delta == 0:
        ending = STAYED
    elif two_decimals(abs(delta)) == "0.00":
        ending = WENT_UP_LITTLE if delta > 0 else WENT_DOWN_LITTLE
    elif won_and_down:
        ending = WON_AND_DOWN
    elif lost_and_up:
        ending = LOST_AND_UP
    else:
        ending = BETTER if delta > 0 else LESS_WELL
    return " ".join(
        (
            opening.format(team=team, actual=actual),
            EXPECTED.format(expected=expected),
            ending,
        )
    )


def _whole_percent(share: float) -> int:
    """``share`` as a whole percentage, a half going up. It is rounded to
    five places first, so float noise from 1 minus a share does not turn an
    exact half down."""
    percent = Decimal(str(round(share, 5))) * 100
    return int(percent.quantize(Decimal(1), rounding=ROUND_HALF_UP))
