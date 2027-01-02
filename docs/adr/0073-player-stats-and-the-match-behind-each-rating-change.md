# 0073. Player stats, and the match behind each rating change

- Status: Accepted
- Date: 2026-11-29
- Amended by: issue #405, 2026-11-29 (each rating in the rating lookup carries `matches_played` and `last_played`; another Account gets them only on `singles` and `doubles`)
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: the rating means in stats count every partner and opponent whose Account is active, shown to another Account under `stats_visibility` alone; a history item's match code no longer depends on any history or rating setting)
- Amended by: [ADR 0098](0098-preview-own-profile-as-signed-in-players-see-it.md) (#440: `view_as=signed_in` on the stats and the rating history shows a player their own as another signed-in Account sees them)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: the category entries of the ratings and stats are category stats, not official OPEN ratings)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: partner sharing no longer excludes players aged 13 to 17; partner sharing of stats still needs its own decision)
- Amended by: [ADR 0156](0156-rating-change-on-a-players-match-list.md) (#787: each match on a player's match list shows every signed-in Account the change it made to that player's rating, doubles included, so a viewer can tie a doubles change to its match and work out the match's category, and with it its players' gender divisions; the history's own match codes do not change)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`, and the mean ratings are means of shown ratings)

This answers issue #359.

## Context

Players should see what their rating is built from. Before this, the app could show each format's rating, its reliability, and the rating history, but not the player's record or which match moved the rating and by how much. The issue asks for per-format stats in one request, shown to others by the existing `stats_visibility` setting, and for each rating history row to name its match and its change. The frontend (openpickleball/frontend#334) shows the player's own record on Home and their stats and "What moved it" list on the Ratings tab. The player profile (openpickleball/frontend#364) also asks for the share of points won.

Several existing rules limit what may be shown:

- The backend never reimplements rating math (hard rule 2). Counts, sums, and plain means of stored game scores and stored ratings are allowed; a change per match is the stored engine `delta`, never a recomputed one.
- A match's rating format is never returned by the API, because a category value (`mixed_doubles`, `doubles_men`, `doubles_women`) reveals every player's gender division (ADR 0024). A Rating in a category reveals only the player's own division, which ADR 0009 accepts.
- Ratings follow `rating_visibility` (ADR 0031), and never go out without their reliability.
- A match history shows other Accounts only confirmed matches, and only while `match_history_visibility` lets them (ADR 0015).

The first version of this change named the match on every live update row and keyed stats by every rating format for every viewer. Review found four leaks: a history row pairs its match code with its category rating format (and the overall doubles row of the same match, written in the same transaction, pairs with it by time), so a viewer who can see the match's four players learns all four divisions; per-category match counts next to a visible match history do the same; with one doubles match, the exact mean partner rating identifies the partner, even when the player's match history is private; and a singles row's match code with its stored delta, the match's scores, and the published engine config let a viewer solve for the opponent's rating at the time, a minor's private rating or an adult's private rating history included.

## Decision

- **A stats operation.** `GET /api/v1/players/{code}/stats` (`get_player_stats`, on the ratings router) returns the player's OPEN Code, `demonstration: true`, and one entry per rating format with a counted match. It needs sign-in and the per-Account throttle, and follows `stats_visibility` (`PlayerPrivacy.visible_to`): the player always sees their own; another Account sees them only at signed-in and only while the player's Account is active; anyone else gets the same 404 as an unknown or malformed code. It reads no age.
- **What counts.** Only `Match.objects.counted()` matches. Formats are keyed like ratings: a singles match under `singles`, a doubles match under its own rating format and under overall `doubles`, once when its own format is `doubles`. `apps/ratings/stats.py` (`player_stats`) takes two queries however many matches there are.
- **What each entry holds.** `matches_played`, `wins` and `losses` (the team that won more games won), `games_played`, `points_won` and `points_lost` (the stored game scores from the player's side), the points per game won and lost, `points_won_percentage` (points won over all points played), and, for doubles formats, the mean partner and opponent rating with the mean reliability of the same players, and `demonstration: true`.
- **Mean ratings are current ratings.** A partner or opponent counts once per counted match, with their current stored rating and reliability in the entry's format (overall `doubles` for the `doubles` entry). The rating each one had at the time of the match is not stored for matches a replay rated, so it is not used. A pair counts only when the viewer may see that player's current ratings: the viewer's own Player, or a Player at signed-in whose Account is active. So a mean never holds a minor's private rating or a deleted player's.
- **What other Accounts see of stats.** Another Account gets only the `singles` and `doubles` entries; the category entries go to the player's own Account only. Another Account gets the means (and their reliabilities) only while it may also see the player's match history, which already names every partner and opponent; otherwise they are null.
- **The match behind each change.** Each rating history item (`RatingHistoryItemOut`) adds `match` (the causing Match's OPEN Code) and `delta` (the stored engine change). Only a `live_update` row names a match. A `replay` or `removed` row has both null; its `kind` says why it changed. The player's own Account sees every live update's match code. Another Account sees one only when all of these hold: it may see the player's match history, the match is confirmed now (what `list_player_matches` shows it), the match is a singles match, and it may see the opponent's current ratings and rating history (the viewer's own Player always counts as shown). Otherwise `match` is null for it, and `delta` is still shown, since the row itself is.
- **Amends ADR 0031**, whose history items carried no match or delta.
- **Matches played and last played on each rating (issue #405).** Each rating in the rating lookup (`RatingOut`) carries the stored `matches_played` (the engine's count) and `last_played`, the values the data export gives. The player's own Account sees them in every format. Another Account sees them only on the `singles` and `doubles` ratings, the same keys it gets in stats, and gets null on `mixed_doubles`, `doubles_men`, and `doubles_women`: a category's count or last date, next to a visible match history, could be tied to matches, and so name a doubles match's category and its other players' gender divisions (ADR 0024). The category rating itself is still shown, as before, since it reveals only the player's own division. As with the match codes, this keeps the API from making the pairing certain; it does not stop every inference, since a rating history shown to the viewer still lists each category row's time (see Consequences).

## Consequences

- A doubles change on another player's history never names its match, so the "What moved it" link on another player's page works for singles only, and only where the opponent shows their ratings and rating history. The player's own page names every match.
- The player's own history pairs each doubles match's code with its rating format, so the player learns the category of their own doubles matches, and with it their partners' and opponents' divisions. The player's own data export (ADR 0051) already pairs them the same way, so this tells the player nothing new. The same holds for a singles opponent's rating at the time: the player already holds the match and their own delta. Whether either should is open for the project owner; narrowing it would mean dropping the code from the player's own doubles rows and from the export.
- Hiding a code does not stop every inference: another Account still sees each row's rating format, time, and delta, and a visible match history's dates, so it can often pair a row with its match by time, as it could before this change. The rule keeps the API from making that pairing certain.
- Stats show what a match did once it counts: comparing stats before and after a new match shows its result and points, whoever may see them.
- `matches_played` in stats counts every counted match. A rating's own `matches_played` is the engine's count, which can be lower (a match the engine does not count, or one not yet in a replay). The two can differ.
- A player aged 13 to 17 starts with stats private, like every other setting (`create_player()`); one who widens them shows other Accounts only `singles` and `doubles`, so not their division.
- Partner sharing of stats, and its exclusion of players aged 13 to 17, needs its own decision (#96). The partner match operations (#32, ADR 0085) share no stats.

## Alternatives considered

- **Every match code and every format to every viewer allowed to see the history or stats.** Rejected: it returns a match's category through the history and the counts, against ADR 0024.
- **Show a singles code whatever the opponent's rating visibility.** Rejected: the delta and the scores would give away a rating the viewer may not look up. The rating values on consecutive rows already allowed an estimate by time, so the code only makes the pairing certain, but certainty is what makes the inversion exact.
- **Drop the code only from category rows.** Rejected: the overall `doubles` row of the same match is written in the same transaction, so its time pairs it with the category row.
- **Ratings at the time of each match for the means.** Rejected for now: they exist only for matches rated live, and a replay stores no per-match row.
- **Round the means, or need several matches before showing them.** Rejected: hiding them while the match history is hidden removes the fingerprint without a threshold to tune.
