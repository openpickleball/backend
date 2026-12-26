# Peak ratings: guidance for organizers

This page is for organizers who set division rules for their events. It explains the peak ratings OPEN publishes and how OPEN recommends using them (#174, [ADR 0079](adr/0079-peak-ratings.md)).

No OPEN rating is live yet, so every rating, and every peak, is not final and can change. Do not decide who may enter an event with them until OPEN publishes ratings.

## The short version

- To check which division a player may enter, look at their **window peak** and their **current rating**, and use the higher one.
- The window peak is the player's highest rating from a match played in the last 12 months.
- This is a recommendation. OPEN never checks divisions and never refuses an entry. Your division rules are yours.

## Why not only the current rating

A current rating can go down. A player who wants a lower division can lose matches on purpose before the event. The window peak stays up when that happens, until the match that set it is more than 12 months old.

## What OPEN publishes

For singles and for doubles, OPEN publishes two peaks:

- **Window peak.** The highest rating the player had right after a match played in the window. Use this one for divisions. It is empty when no match counts in the window. OPEN never fills it in with another rating.
- **Lifetime high.** The highest rating right after any match. It is a stat for a player's profile. A rating from years ago says little about how someone plays today, so don't use it for divisions.

Mixed, men's, and women's doubles have peaks too, but those are category stats, not official OPEN ratings. You see them only when the player shows their gender division.

Each peak comes with its **reliability**, from 0 to 100. Always show it next to the rating. A rating can swing a lot in a player's first matches, so a high peak with a low reliability may be a guess that came out too high.

## What to watch for

- **New matches take up to about a week.** Peaks come from a full recalculation of every match, which normally runs about once a week. After a recent win, the current rating can be higher than the peak. That is why you look at both.
- **No peak does not mean a low rating.** A player whose first matches are from this week has a current rating and no peak yet.
- **A disputed match does not count.** Any player in a match can dispute it. The match then leaves the peak, and the rating. It comes back, after the next recalculation, if everyone who disputed it withdraws, or if the organizer of that event confirms the result. If nobody settles the dispute within 30 days (the default), the match is voided and stays out. The peak does not tell you that this happened, so if it dropped shortly before your event, ask the player. If the match was at your own event, a verified organizer can usually settle the dispute.
- **Voided and corrected matches are gone.** Once the ratings are recalculated, normally within minutes, no peak rests on a voided match or on wrong scores.
- **Peaks can change without a new match.** Every recalculation rates all matches again, so a correction to one match can move the ratings after it.

## Who can see peaks

Every signed-in player can see them, while the player's account is active. This includes the peaks of players aged 13 to 17.

The player also sees the date of the match behind each peak. Others see it only for singles, and only when they can see the opponent's ratings.

## For developers

- **In OPEN:** `GET /api/v1/players/{code}/peak-ratings` (`get_player_peak_ratings`). `window_days` and `window_start` give the window, and `replay` says which recalculation the peaks come from.
- **For partner apps:** add `include_peaks=true` to the batch lookup, `GET /api/v1/partner/ratings`, or `"include_peaks": true` to the body of `POST /api/v1/partner/ratings/lookup`. Each player found then has `peak_ratings`, for singles and doubles, next to their current ratings. It needs the `ratings:read` scope and gives no dates of matches.
- A deployment sets the window with `OPEN_PEAK_RATING_WINDOW_DAYS` (default 365).
