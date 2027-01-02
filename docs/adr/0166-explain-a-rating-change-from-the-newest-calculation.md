# 0166. Explain a match's rating change from the newest calculation

- Status: Accepted
- Date: 2026-12-26
- Amends: [ADR 0101](0101-rating-change-on-my-matches.md), [ADR 0106](0106-rating-change-on-a-single-match.md), and [ADR 0156](0156-rating-change-on-a-players-match-list.md) (where the change on a player's own matches comes from, and what the match page returns)
- Settles: what [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) left to #702
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`)

This answers issues #501 and #702. The project owner chose it on #501, with the wording below.

## Context

A match shows how much it moved the player's rating. Players also want to know why. A win can lower a rating, because only the share of the points counts.

The change came from the live update in the rating history (ADR 0101). A replay's history rows name no match, so a match only a replay rated showed no change.

Since ADR 0162, OPEN stores for each match the share of the points the engine expected and each player's change. Every replay replaces those values. So the change from the live update and the stored expected share can disagree. In a made-up test on engine 1.1.0, a match first lowered a rating by 0.06. After a replay that counted late matches, the same match raised it by 0.13. "You did better than expected, so your rating went up" would have been shown next to "-0.06".

## Decision

- **For the player, `rating_change` comes from the match's current `ratings.MatchUpdate` row.** This holds for `list_my_matches`, `get_match`, and the player's own list in `list_player_matches`. It is the player's own `delta` in `singles`, or in overall `doubles` for every doubles match, never a category row. `provisional` is true while the row has no replay. The shape stays the same, and nothing is computed (hard rule 2).
- **Null** when the match does not count now, also while an old row still exists, and when there is no row.
- **Everyone else keeps the live update's change.** Another viewer of `list_player_matches`, and the player's preview (`view_as=signed_in`), get exactly what [ADR 0156](0156-rating-change-on-a-players-match-list.md) says: the live update's delta from the rating history, null when only a replay rated the match, and null while another player in the match has hidden ratings. [Why](#why-others-do-not-get-the-newest-change) is below.
- **`get_match` adds `rating_change_explanation`,** the viewer's own, as text to show as it is. It is null exactly when the match does not count now. The lists do not have it. Its schema is `MyMatchPageOut`.
- **One query decides everything on the match page:** whether the match counts, whether a player is hidden, the number, and the text. A live update, a replay, or a dispute that commits meanwhile cannot make them disagree.
- **The backend writes the sentences,** so every app says the same. They are in `apps/ratings/explanations.py`.

### The words

In singles, "Your team" is "You". The percentages are examples.

| Case | Text |
| --- | --- |
| Won, rating went up | Your team won 69% of the points. From the ratings before the match, OPEN expected about 50%. You did better than expected, so your rating went up. |
| Won, rating went down | Your team won the match with 55% of the points. From the ratings before the match, OPEN expected about 79%. Ratings follow the share of points, not who wins, so your rating went down. |
| Lost, rating went up | Your team lost the match with 40% of the points. From the ratings before the match, OPEN expected about 21%. Ratings follow the share of points, not who wins, so your rating went up. |
| Lost, rating went down | Your team won 31% of the points. From the ratings before the match, OPEN expected about 50%. You did less well than expected, so your rating went down. |
| Both shares round to the same percentage | Your team won 44% of the points, about what OPEN expected from the ratings before the match. Your rating barely changed. |
| The change shows as 0.00 | The first two sentences, then: Your rating went up, by less than 0.01. (Or "went down", or "Your rating stayed the same.") |
| A change is stored, and another player's ratings are hidden | We can't explain this change. |
| The match counts, and no change is stored | We don't have a rating change to show for this match. |

At most one of these is added to an explained change, the first that applies:

| When | Added |
| --- | --- |
| The player's reliability after the match is under 30 | Ratings move more while OPEN is still getting to know a player, and less as they play more. |
| The match is self-reported | Matches that players report themselves move ratings less than league or tournament matches. When the same two teams report several within 90 days, each one counts less than the one before. |
| No replay has rated the match yet | This can still change when OPEN next recalculates ratings. |

`rating_change.provisional` always says whether a replay has rated the match, also when another sentence is added.

### Why the size is not explained

OPEN does not store how much a match counted, how much a repeat lowered that, or how sure the engine was about the player. The backend may not work them out (hard rule 2). So the added sentences are general rules. They do not claim to be the reason for this match's number.

### What the sentences rest on

They are true while the engine's `win_weight` is 0, so that only the share of points moves a rating, and while self-reported matches weigh least and repeats of them less each time. `apps/ratings/tests/test_explanations.py` pins these. A new parameter set that changes one needs this record read again. If a stored change ever goes against its shares, the text is "We can't explain this change."

### Why others do not get the newest change

One replay gives every match a change from one consistent calculation. Every player starts at the same default rating, so someone who sees all of a player's changes can add them up and get the rating after each match.

- **It would date a `doubles` peak.** The sum that equals the peak names the match behind it. [ADR 0079](0079-peak-ratings.md) withholds that date from others, because one match often sets the overall and the category peak. The match would then give away its category, and so the gender divisions of four players. ADR 0156 accepted that cost for matches rated live only.
- **It would give back a hidden change.** With one match hidden because of an inactive player, its change is what is missing from the sum.

The live update's changes do not add up like that once a replay has moved ratings, and they leave out every match only a replay rated. Showing others the newest change would widen what ADR 0079 and ADR 0156 accepted. That needs its own decision by the owner.

### Privacy of the text

- The text is about the viewer's own match, and names no other player, no other player's value, and no doubles category.
- While another player in the match has an inactive Account, the text gives no share, direction, or reason. The expected share, with the public engine config, could be used to work out that player's rating. The viewer still sees their own number, as before.
- That line tells the viewer only what the match already shows them: the player is labeled "Inactive player" or "Deleted player", with no code ([ADR 0139](0139-deleted-and-inactive-player-labels.md)).
- In every other case, `get_player_performance` already shows the player both shares.

## What does not change

- **The rating history keeps the live update's delta.** It is the record of what OPEN showed then. So for one match, the history and the match can show different numbers.
- **The data export does not change.** It holds the rating history. This settles the question ADR 0162 left to #702.
- The emails, the webhooks, and every partner operation stay the same.

## Consequences

- **The player and another viewer can see different numbers for one match.** After a replay, the player sees the new change, and everyone else sees the live update's. For a match only a replay rated, the others see none.
- **On the player's own matches, a past match's number can move** after a late match, a correction, a void, or an engine release. ADR 0101 avoided that. The number is now the one that fits the current ratings.
- A match only a replay rated shows the player its change: a late match, a correction, a match that counts again after a dispute, and the first match after an engine release.
- **The player sees no change for a match with no row.** That is so after the deploy until the first replay, for matches rated before ADR 0162. Production has no matches yet, so nobody sees that.
- **A match that counts again** shows its stored change at once when no replay ran in between, because its row is still there. When a replay ran without it, it shows the player none until the next replay rates it. Everyone else sees the live update's change all along, which the rating history kept.
- A fifth self-reported match between the same two teams in 90 days does not count toward ratings. OPEN does not store that reason for a player, so the text says there is no change to show.
- `get_match` returns `MyMatchPageOut`, so a generated client sees a new type name.

## Alternatives considered

- **The newest change for every viewer.** One number for a match, whoever looks. Not built, for the reasons above.
- **Only the explanation, with the number left as it was.** The explanation would be missing whenever a replay changed the number, and for every match only a replay rated. Rejected by the owner.
- **Nothing.** The app could show the two shares from `get_player_performance`, without the reason and not on the match page. Rejected by the owner.
- **Store the live update's values beside the replay's.** The number and reason would agree, but about an old calculation, and a match only a replay rated would still need the new one. Rejected.
