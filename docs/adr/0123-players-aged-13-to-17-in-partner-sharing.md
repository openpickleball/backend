# 0123. Players aged 13 to 17 in partner sharing

- Status: Proposed
- Date: 2026-12-10
- Amends: [ADR 0009](0009-personal-data.md) ("Players aged 13 to 17" and its Consequences), [ADR 0002](0002-player-identity.md), [ADR 0011](0011-duplicate-match-detection.md), [ADR 0071](0071-player-profile-pictures.md), [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md), [ADR 0074](0074-player-rankings.md), [ADR 0075](0075-in-app-notifications-and-web-push.md), [ADR 0077](0077-leaving-rankings.md), [ADR 0078](0078-partner-records-and-head-to-head.md), [ADR 0083](0083-interim-platform-player-links.md), [ADR 0085](0085-partner-match-submission-and-reads.md), [ADR 0086](0086-partner-rating-reads.md), [ADR 0091](0091-partner-bulk-match-submission.md), [ADR 0092](0092-partner-bulk-check.md), [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md), [ADR 0109](0109-rating-percentiles.md), [ADR 0114](0114-where-the-partner-sandbox-runs.md), [ADR 0115](0115-log-in-with-open.md), and [ADR 0116](0116-remembered-link-consent.md)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: a platform that a player, aged 13 to 17 included, allowed `eligibility:read` also sees the player's age and gender division)

This answers issue #535.

## Context

ADR 0009 left players aged 13 to 17 out of all partner sharing until they turn 18. Partner match reads, rating reads, batch lookups, bulk answers, platform player IDs, and Log in with OPEN all followed one rule, `apps.players.sharing.shared_with_partners`: an active Account, a birth year and month, and 18 or older.

Two more things kept them out:

- **The frozen rating columns.** ADR 0097 retired `rating_visibility` and `rating_history_visibility`: every signed-in Account sees current ratings and rating history, and nobody can change either setting. The partner rating reads still read their stored values (ADR 0086). `create_player()` stores `PRIVATE` for every player created at 13 to 17, so those players would never be shared, not even after 18.
- **Log in with OPEN.** Approval refused a player under 18 with its own message (`LINK_NOT_ALLOWED_AGE`), and so did the remembered consent path (ADR 0115, ADR 0116). Interim platform player links refused them too (ADR 0083).

The project owner decided on #535 (2026-12-07): under 13 is not allowed, unchanged. A player aged 13 to 17 keeps stricter privacy settings in OPEN, unchanged. Outside those settings, a player aged 13 to 17 is treated like every other player. A rating is an assessment of skill at a game, not sensitive data, and the standard works only if every player who plays a match that counts can be rated, looked up, and linked the same way.

## Decision

- **The partner sharing rule.** `shares_with_partners` and `shared_with_partners` need an active Account and a birth year and month that were not removed. A player aged 13 to 17 passes like an adult. The rule keeps one age test, a floor at 13: a Player whose stored birth year and month make them under 13 (a wrong value found before a moderator removes it, ADR 0059) is never shared. The under-13 rule never loosens.
- **Partner rating reads stop reading the deprecated columns.** `ratings_shared_with_partners` and `rating_history_shared_with_partners` are exactly `shared_with_partners`. Neither reads `rating_visibility`, `rating_history_visibility`, or the privacy row at all. ADR 0097 already shows both to every signed-in Account, so a partner still never sees more than a signed-in Account.
- **Log in with OPEN.** Approval and the remembered consent path no longer refuse a player under 18. `LINK_NOT_ALLOWED_AGE` is removed. A Player that is not shared (birth year and month removed, or an inactive Account) gets 403 `link_not_allowed` with fixed text that names no age: "This OPEN player profile cannot be linked to a partner app." An Account with no Player keeps its own text.
- **Platform player links.** `link_by_player_token` (`PUT /api/v1/me/platform-link`), `GET /api/v1/me`, and `shared_platform_player_ids` follow the same rule, so they no longer refuse or hide a player aged 13 to 17.
- **Percentiles.** The code already read no age (ADR 0109). A player aged 13 to 17 still has no percentile while `ranking_visibility` is locked private before 18: the setting decides, not the age. Descriptions now say so.
- **What partners see does not grow.** For a player aged 13 to 17, as for an adult: the OPEN Code, ratings and rating history (singles and doubles only), and the platform's own player ID. Never a birth year or month, city or region, gender division, or picture. No partner operation returns a display name today; if one ever does, it is "First L." for a player aged 13 to 17 under the default `name_format`.
- **Not changing.** Every before-18 privacy default and lock: `name_format` ("First L."), player search, city and region, rankings, gender division, and picture visibility. The under-13 refusal and removal. Nothing changes on the 18th birthday (ADR 0031).
- **Profile pictures.** The issue left open whether a player aged 13 to 17 may upload a picture. ADR 0107's refusal before 18 stays as it is. A picture is not a skill assessment, so this decision does not cover it.
- **Engine dataset (#485).** Matches of players aged 13 to 17 are included in the de-identified dataset like everyone else's. This answers the item #485 left for the maintainer to confirm.

### How the frozen columns are handled

The issue offered two ways: backfill the frozen columns to `SIGNED_IN`, or stop reading them for partner sharing. This record stops reading them, with no data migration. ADR 0097 records that there were no players when those settings were retired, so the stored values are exactly `PRIVATE` for a player created at 13 to 17 and `SIGNED_IN` for an adult (and `PRIVATE` for a deleted or removed player, already excluded by an inactive Account or a removed birth year and month). Not reading them gives the same answer as a backfill, and `create_player()` needs no change. The columns stay until a later change drops them: the code of the release before still reads them during a deploy.

### Order of work

The published Privacy Policy says OPEN will never share the identity or rating of a player aged 13 to 17 with a partner. The policy change (openpickleball/frontend#523) must be live, with notice to players, before this ships. State privacy laws treat ages 13 to 15 differently in places. OPEN has no money and no lawyer (owner's decision, 2026-12-08), so this decision had no legal review. The steward checks it instead and records that it had none.

## Consequences

- A platform reads a player aged 13 to 17 exactly as an adult: match reads name their OPEN Code and platform player ID, rating reads and lookups return their ratings, and Log in with OPEN links them.
- A "not found" from a partner rating read no longer narrows a player to one created aged 13 to 17 (ADR 0086, consequence 5): it now means only an unknown code, a removed birth year and month, or an inactive or deleted Account.
- Players created at 13 to 17 who are now adults are shared too, since the frozen columns are no longer read.
- The partner rating batch reads one join fewer: the privacy row is not loaded.
- The local partner sandbox's 15-year-old (`sandbox-player-9`) is now shown like an adult, and the adult with private stored rating sharing is gone. A `found: false` example uses an unlinked platform player ID.

## Alternatives considered

- **Backfill the frozen columns to `SIGNED_IN`.** Rejected: a data migration over every Player for the same answer as not reading them, and the columns are deprecated anyway.
- **Keep the age rule.** Rejected by the owner: a standard that cannot rate, look up, or link one age group the same way is not a standard every platform can adopt.
- **Drop every age test from the rule.** Rejected: a Player found to be under 13 still has a birth year and month until a moderator removes them, and the under-13 rule must not loosen.
