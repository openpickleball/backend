# Peak ratings: guidance for organizers

This page is for organizers who set division rules for their events. It explains the peak ratings OPEN publishes and how OPEN recommends using them (#174, ADR 0079).

## The short version

- To decide who may enter a division, OPEN recommends using a player's **window peak**, not their current rating.
- The window peak is the player's highest authoritative rating in a rating format over the last 12 months (the default window).
- Using it is your choice. OPEN never checks divisions and never refuses an entry. Your division rules are yours.

## Why the window peak

A current rating can go down. A player who wants to enter a lower division can lose matches on purpose before the event, then enter at the lower rating. This is sometimes called sandbagging.

A window peak does not drop when the current rating drops. A player's rating has to stay lower for the whole window before their window peak comes down. The window is 12 months by default, so waiting out one season is not enough.

## What OPEN publishes

For each rating format a player has a rating in (singles, doubles, mixed doubles, men's doubles, women's doubles), OPEN publishes two peaks. A rating that no replay has counted yet (a new rating from matches since the last replay) has no peaks until the next replay.

- **Window peak.** The highest rating from a replay in the window (the last 12 months by default; the response gives `window_start`). Use this one for eligibility. It is empty when no replay of the player's ratings ran in the window. It is never filled in with the current rating.
- **Lifetime high.** The highest rating from any replay, ever. It shows what a player has reached. It is labeled apart from the window peak and is not meant for eligibility: a rating from years ago may say little about how a player plays today.

Each peak comes with:

- its **reliability**, as every OPEN rating does. Show it next to the rating;
- the **date** of the replay that set it, and that replay's engine and config versions, so it can be checked (on mixed, men's, and women's doubles, only the player sees them; see below).

Peaks come only from replays: full recalculations of every counted match, run on a schedule and after a match changes. A rating change applied right after one match (a live update) is provisional and never becomes a peak.

## Things to know

- Peaks are taken from replays. OPEN normally replays every player's ratings about once a week (the rating engine's schedule), so a peak is usually at most about a week behind.
- A peak keeps the value a replay published. If a match is voided or corrected after a replay counted it, the peak from that replay stays until it leaves the window (and in the lifetime high for good). If a player's peak looks wrong, talk to them before you decide, and check their match history if it is shown to you.
- After OPEN changes its rating engine settings and recalculates everyone, peaks start again from the new calculation.

Every OPEN rating is a demonstration rating for now, and peaks are too. Do not rely on them for real eligibility decisions until OPEN publishes ratings.

## Who can see peaks

Peaks follow the same privacy rule as a player's current rating. Any signed-in OPEN account can see the peaks of a player who joined at 18 or older, while the player's account is active. A player who joined OPEN at 13 to 17 keeps their ratings, and so their peaks, private until they choose to share them, which they can do from age 18. For mixed, men's, and women's doubles, other accounts see the peak rating and its reliability, but not the date it was set or the engine versions behind it.

## For developers

The API operation is `GET /api/v1/players/{code}/peak-ratings` (`get_player_peak_ratings`). The response gives `window_days` and `window_start`, the first day of the window. A deployment sets the window length with `OPEN_PEAK_RATING_WINDOW_DAYS` (default 365).
