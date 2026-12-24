# 0080. A player's profile shows an age group and gender division

- Status: Accepted
- Date: 2026-11-29
- Amends: [ADR 0009](0009-personal-data.md)
- Amended by: issue #404, 2026-11-29 (the first band is `18+`, so an 18-year-old shows one, by the maintainer's decision)
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: another Account gets a player's doubles category ratings, and their history rows, only while `gender_division_visibility` shows it the division, and a player aged 13 to 17 cannot widen `gender_division_visibility`)
- Amended by: [ADR 0098](0098-preview-own-profile-as-signed-in-players-see-it.md) (#440: `view_as=signed_in` on the profile shows a player their own profile as another signed-in Account sees it)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: the doubles category values `gender_division_visibility` covers are category stats, not official OPEN ratings)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: the profile also shows the age, so the "never the age" rule here no longer holds; `50+` is the only age group; a partner reads the age and gender division of a player who allowed it)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: `age_group_visibility` and `gender_division_visibility` also decide who a community chart by age or division counts; built in #733)
- Amended by: [ADR 0156](0156-rating-change-on-a-players-match-list.md) (#787: a player who shows their gender division can now reveal more than their own: with the change on their match list, a viewer can work out a doubles match's category, and from it the divisions of the match's other players, whatever their own settings)

This answers issue #404.

## Context

The app wants a player's profile to show an age group and a gender division next to their ratings, so players can find partners and opponents in their division. ADR 0009 promised that other players see an Age Group in place of the birth year and month, but left the bands to "the issue that first shows one", and no profile served one. It also said the gender division "is not shown as a profile field".

Several rules bound the answer:

- The birth year and month and the gender division are encrypted (ADR 0046), and the exact age must never leave the server.
- A player created at 13 to 17 starts with every setting at "Only me" (#114, `create_player()`). Nothing widens at 18 (ADR 0031): once a setting is set, only the player widens it.
- ADR 0024 and ADR 0073: a stored category rating format (men's, women's, or mixed doubles) reveals the gender division of all four players, so the API never shows it to other viewers.
- ADR 0074 and ADR 0077 (both since accepted) offer no age group rankings, because a list that changes when a player moves band reveals the month of their birthday.

## Decision

The maintainer decided the settings, their defaults, and what the profile shows on #404. The maintainer gave the bands as an example; the exact bands, the rule for an 18-year-old, and letting a player aged 13 to 17 turn either setting on (no age lock) are this change's choices, for the maintainer to confirm in review. So is accepting the consequences below.

### Two new privacy settings

`players.PlayerPrivacy` gains `gender_division_visibility` and `age_group_visibility`. Each is an ordinary Privacy Setting: "Signed-in players" (`signed_in`) or "Only me" (`private`), checked by `PlayerPrivacy.visible_to`, like the city and region.

- A player created as an adult starts with both at `signed_in`.
- A player created at 13 to 17 starts with both at `private`, as with every other setting. Nothing changes at 18 (ADR 0031): a player who joined as a minor stays hidden until they change the setting.
- The player may change either at any age. A player aged 13 to 17 may show their gender division. Their age group stays hidden while they are under 19 (below), whatever the setting.
- The model default is `private`, so a row made outside `create_player()` fails closed.
- Account deletion and a moderator's under-13 removal set both to `private`, with every other setting.
- A change records the usual `privacy.change` Audit Event with the old and new levels.

The migration gives every existing privacy row `private`, then sets both to `signed_in` for each existing Player who was an adult when created, judged at the issue time of the Player's OPEN Code (`public_ids.IssuedCode.issued_at`). A Player with no birth year and month, or no recorded code, stays `private`. So the migration never widens a setting for a player who joined as a minor.

### The profile

`GET /api/v1/players/{code}` (`PlayerProfileOut`) gains two fields, for signed-in Accounts only:

- `gender_division`: `mens` or `womens`, while `gender_division_visibility` lets the viewer.
- `age_group`: a band label, while `age_group_visibility` lets the viewer.

Each is null when the setting hides it from the viewer, and in the cases below, so the answer never says why. A Player whose birth year and month or gender division were removed (#190, #116) shows neither field.

### Age bands

The bands follow the age divisions organizers use: `18+`, `35+`, `50+`, and `65+` (`apps/players/age.py`, `age_group()`). A player's band is the highest one their age has reached, with the age worked out the way every age limit is (the end-of-month rule, on the date at UTC-12, ADR 0017). The server computes the band, so the birth year, the month, and the exact age never leave it.

A player under 18 has no age group: null. That covers every player aged 13 to 17, so there is no "Under 18" label. An 18-year-old shows `18+`, and so does every player aged 19 to 34.

### What does not change

- Partners see neither field. No partner output changes.
- The data export holds both new settings in `profile.privacy`. It still pairs the player's own rating history with match codes and rating formats, since the player played those matches (#359 finding, ADR 0073).
- Every limit that hides a category rating format from other viewers (ADR 0024, ADR 0073) stays, everywhere. A player who shows their gender division reveals only their own division. A category format reveals the divisions of the other three players too, and some of them may hide theirs.
- No rankings change. `age_group_visibility` and `gender_division_visibility` cover the profile only, so neither is consent to a ranking. ADR 0077 (since accepted) requires any later age group ranking to add its own setting.

## Consequences

- ADR 0009's "not shown as a profile field" for the gender division no longer holds: it is shown to signed-in Accounts by default for adults.
- ADR 0009's "a band never reveals the birth year or month" holds for one look at a profile, but not for a viewer who looks again over time. A band changes on the last day of the birth month (at UTC-12), so a viewer who checks every day learns the exact birth month and year when the player turns 18, 35, 50, or 65. ADR 0077 (since accepted) refuses this for rankings, where one list shows it for every player at once. This change accepts it on the profile, because the player can hide the band.
- An adult who never opens the settings shows both fields to every signed-in Account. The migration gives both to every existing Player who was an adult when created, even one who had set every other setting to "Only me". A signed-in Account that finds players through search (ADR 0018) and reads each profile can collect the gender division and band of every such adult, slowed only by the per-Account throttles. ADR 0074 (since accepted) offers men's and women's doubles rankings only together with ADR 0077's `division_ranking_visibility`, because such a list is a list of women or of men; they ship together, so an adult in them by default can leave them. This change accepts the default on the profile, one player per request, with the setting to hide it.
- "Only me" on `gender_division_visibility` hides only the profile field. A current Rating in `doubles_men` or `doubles_women` still reveals the division wherever `rating_visibility` shows the player's ratings (ADR 0002, ADR 0031), as ADR 0009 already accepts. The setting's API description says so, so the app can tell the player.
- The Privacy Policy, which the app serves, must say what others now see, in the same release. The personal data inventory lists what others see, and openpickleball/frontend#367 holds the wording for the policy.

## Alternatives considered

- **Show "Under 18" for players aged 13 to 17.** Rejected: it marks a minor to every viewer.
- **Off by default for adults too.** Rejected by the maintainer: players want to find partners and opponents in their division.
- **Wait for the shared visibility switches in #323.** Rejected: per-field settings follow the existing pattern and can land now.
- **Leave 18-year-olds without a band.** Rejected by the maintainer: an 18-year-old is an adult, so `18+` is the first band and covers 18 to 34.
- **Finer bands (every five years from 50).** Not chosen: each finer band says more about the birth year.
