# 0097. Match and rating history visible to every signed-in player

- Status: Proposed
- Date: 2026-12-05

This answers issue #459. It amends [ADR 0009](0009-personal-data.md), [ADR 0015](0015-first-party-match-endpoints.md), [ADR 0018](0018-player-search-by-display-name.md), [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md), [ADR 0074](0074-player-rankings.md), [ADR 0077](0077-leaving-rankings.md), [ADR 0078](0078-partner-records-and-head-to-head.md), and [ADR 0086](0086-partner-rating-reads.md), and the defaults #114 set for players aged 13 to 17.

## Context

A rating is only trusted if others can see how a player got to it. Until now a player could hide their match history and rating history, and every player aged 13 to 17 started with both hidden. Their current ratings were hidden too, behind `rating_visibility`, which they could not widen before 18 (ADR 0031). An adult who played a minor then had a rating change that others could only partly check. Minors playing adults is common.

The project owner decided on #459 (2026-12-03): what feeds a rating is always visible to signed-in players, for every player, minors included. Everything else keeps its privacy setting, and a player aged 13 to 17 still starts with every remaining setting at the most private level. Partner sharing is out of scope. The maintainer confirmed on 2026-12-05 that there are no players yet, so no advance notice and no feature switch are needed.

## Decision

- **Always shown to signed-in Accounts.** A signed-in, active Account sees, for every player whose Account is active, minors included:
  - the confirmed matches in the player's match history, with scores (`GET /api/v1/players/{code}/matches`);
  - the rating history, with the match behind each live update under ADR 0073's other rules (`GET /api/v1/players/{code}/rating-history`);
  - the current ratings (`GET /api/v1/players/{code}/ratings`);
  - the profile (`GET /api/v1/players/{code}`), which already needed no setting. The display name follows the player's `name_format`, so a player aged 13 to 17 keeps `first_last_initial` until they change it at 18 or later (ADR 0062).
- **Nothing new without sign-in.** Every one of these still needs sign-in. A signed-out request, an inactive viewer, and any viewer of a player whose Account is inactive see nothing more than before. One check, `PlayerPrivacy.shown_to_signed_in()`, decides it: the player's own Account, or any other active Account while the player's Account is active.
- **Unchanged.** Pending and disputed matches show only to their participants, and disputes to the Event's Organizer (ADR 0015, ADR 0034). Every other setting keeps its default and its lock for players aged 13 to 17: `name_format`, `search_visibility`, `city_region_visibility`, `home_club_visibility`, `gender_division_visibility`, `age_group_visibility`, `stats_visibility`, and the ranking settings. Another Account still gets only the `singles` and `doubles` keys wherever ADR 0024 and ADR 0073 limit them.
- **Three settings retired.** `match_history_visibility`, `rating_history_visibility`, and `rating_visibility` are no longer privacy settings: they are out of `PlayerPrivacy.SETTINGS`, the API (`PrivacyIn`, `PrivacyOut`), `update_privacy()`, and the data export. No first-party read, ranking, search, or stat reads them. The columns stay for now, because code from the release before this one reads them while a deploy rolls out. `create_player()` still writes them with the values it wrote before (only the player for a player aged 13 to 17, signed-in players for an adult). A later change drops `match_history_visibility` once this release is live.
- **Stats, partner records, and head-to-head** (ADR 0073, ADR 0078) need only `stats_visibility` now. The partner and opponent rating means in stats include every partner and opponent whose Account is active, since their ratings are shown to the viewer anyway. A partner records list and a head-to-head record need `stats_visibility` at signed-in players (and active Accounts), no longer the match history setting, since the match history they summarize is always shown.
- **Player search** (ADR 0018, as amended for #383) carries each result's current `singles` and `doubles` ratings to another Account without a setting.
- **Rankings use only the ranking settings.** `ranking_candidates()` no longer reads `rating_visibility`. To keep every player aged 13 to 17 out of every ranking, `ranking_visibility` (the main switch) gets the before-18 lock `search_visibility` and `city_region_visibility` have: `update_privacy()` refuses widening it to signed-in players while `is_name_format_locked()` (13 to 17 on the age limit date, or no birth year and month), with a fixed 422 on that field. Narrowing and the stored value are always accepted. A player aged 13 to 17 starts at only the player, as before. A data migration sets `ranking_visibility` to only the player on every row whose `rating_visibility` is only the player, so nobody, minor or not, appears in a ranking they are not in today. `area_ranking_visibility` and `division_ranking_visibility` stay unlocked: they have no effect while the main switch is at only the player. Nothing widens at 18, so no ranking changes on a birthday.
- **Partner sharing does not change.** Players aged 13 to 17 stay out of all partner sharing (ADR 0009). The partner rating reads (ADR 0086) keep reading the stored `rating_visibility` and `rating_history_visibility` values. Nobody can change them any more, so they are frozen at their stored values until a separate decision on partner sharing. Dropping those two columns waits for that decision. Partner match reads (ADR 0085) are unchanged.

## Consequences

- An adult who plays a minor can check every change to their rating: the minor's matches, rating history, and current ratings are shown to them.
- A signed-in Account no longer learns from a 404 on the rating lookup that a player was created aged 13 to 17, as ADR 0031 noted: every active player's ratings now answer the same way.
- A player aged 13 to 17 can no longer hide their confirmed matches or rating history, which ADR 0009 and #114 let them start hidden. Their display name stays "First L." and every other detail stays hidden by default.
- A men's, women's, or mixed doubles rating, and its rows in the rating history, now show signed-in Accounts the gender division of a player aged 13 to 17, even while their `gender_division_visibility` is at only the player. That setting covers the profile only, and ADR 0009 accepts that a category rating reveals the division, as it already did for adults. Showing only `singles` and `doubles` to others for minors would need an age read, and the answer would change on an 18th birthday.
- Account deletion and a moderator's under-13 removal still set the three retired columns to only the player, as they did while they were settings, so partner sharing reads the same values it did before.
- A player created aged 13 to 17 who turns 18 can no longer widen `rating_visibility`, so partner rating reads stay closed to them until the partner sharing decision. A partner learns nothing new about anyone.
- The privacy settings screen in the PWA and the Privacy Policy describe three settings that no longer exist. The frontend removes the toggles and the wording. A client that still sends one of the three keys gets a 422 for an unknown key.
- A player aged 13 to 17 who had set `ranking_visibility` to signed-in players can no longer do so before 18, and the migration resets it. They appeared in no ranking before, so nothing they see changes.
- The follow-up that drops `match_history_visibility` also removes its write in `create_player()`.

## Alternatives considered

- **Keep `rating_visibility` as the rankings' main switch for minors.** Rejected: nobody can change it any more, so a player created aged 13 to 17 could never join a ranking, even at 18 by their own choice, and the column could never be dropped.
- **Only the ranking settings, with no lock.** Rejected: a player aged 13 to 17 may set `ranking_visibility` to signed-in players today (ADR 0077), so they would start to appear in rankings.
- **Hide minors from rankings by age.** Rejected for the reason ADR 0074 gave: the list would change on an 18th birthday.
- **Let partner rating reads follow the age rule alone.** Rejected for now: ADR 0086 rejected it because the answer for a player created aged 13 to 17 would change on their 18th birthday, and partner sharing is outside this decision.
- **Drop the three columns in the same release.** Rejected: code from the release before this one reads them during a deploy.
- **Accept and ignore the three keys in the API.** Rejected: a client would believe it hid something it did not.
