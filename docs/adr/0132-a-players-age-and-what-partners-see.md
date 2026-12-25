# 0132. A player's age, the 50+ age group, and what partners see

- Status: Proposed
- Date: 2026-12-12
- Amends: [ADR 0009](0009-personal-data.md), [ADR 0064](0064-organizer-and-application-vetting.md) (the partner sharing rules), [ADR 0080](0080-profile-age-group-and-gender-division.md) (replaces its "never the age" rule and its age bands), [ADR 0086](0086-partner-rating-reads.md), [ADR 0115](0115-log-in-with-open.md), [ADR 0121](0121-partner-api-versioning-and-deprecation.md) (a third Log in with OPEN operation is in the partner contract), and [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md)
- Amended by: issue #627 (the consent text says "gender", as the app does: "See your OPEN player ID, age, and gender, to check which events you can enter, whatever your OPEN privacy settings say." It still names all three things shared.)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: a community chart may group adults who show their age into bands of 10 years or more, by their age on January 1; no list of players shows an age; built in #733)

This answers issue #563.

## Context

ADR 0080 gave a player's profile an age group (`18+`, `35+`, `50+`, or `65+`) and kept the age on the server. Players want to see an age, and 50+ is the only age line that matters for play.

Partners saw neither an age nor a gender division (ADR 0009, ADR 0123). A platform that registers players for events needs both, and for junior events it needs the age of a player aged 13 to 17.

The project owner decided on #563 (2026-12-11):

1. OPEN's app shows no age for a player under 18, whatever the setting. The age appears at 18.
2. An adult's age follows the existing `age_group_visibility` setting. A player created as an adult starts at "Signed-in players".
3. Partners see a player's age and gender division to check event eligibility, whatever the player's OPEN privacy settings, players aged 13 to 17 included. Those settings govern OPEN's own app. The player agrees to this sharing when they link their account to a partner's app.

The owner left three points to this record: which players it covers, which partner operations carry the fields, and the words on the consent page. The answers below are this change's choices, for the owner to confirm in review.

## Decision

### In OPEN's app

- **The age.** `GET /api/v1/players/{code}` (`get_player`) returns `age`, in whole years, while `age_group_visibility` lets the viewer. It is null under 18 for every viewer, the player included.
- **One age group.** `age_group` is `50+` from age 50, with no upper limit, and null below. `18+`, `35+`, and `65+` are gone. A player aged 65 or older shows `50+`.
- **One setting for both.** `age_group_visibility` keeps its name and covers `age` and `age_group`. No stored setting changes. A player who joined at 13 to 17 stays at "Only me" at 18 until they change it (ADR 0031). A player aged 13 to 17 who sets it to "Signed-in players" shows their age to others once they are 18.
- **How the age is worked out.** The same way as every age limit (ADR 0017): the player counts as born on the last day of their birth month, on the date at UTC-12. So an age changes at 12:00 UTC on that day. A player born in February of a leap year has their birthday on March 1 in a common year. A player born in February of a common year changes age on February 28 in every year, leap years included.
- **Removed data.** A Player whose birth year and month or gender division were removed shows no age, age group, or division.

### For partners

- **One operation.** `GET /api/v1/me/eligibility` (`get_linked_player_eligibility`) returns the player's OPEN Code, `age`, and `gender_division`, whatever the player's privacy settings. No other partner operation returns either field: not ratings, history, matches, bulk answers, Organizers, or the platform link.
- **Its own scope.** The operation needs `eligibility:read`, one of the linking scopes (`LINKING_SCOPES`). It is not part of `profile:read`, because players who linked before this change saw a consent page that did not mention an age. A platform that only needs ratings does not ask for it, so it never receives a minor's age.
- **Only linked players, proven by the player's own token.** The token holds the scopes the player approved, and it stops when the player removes the app or a moderator withdraws linking, suspends, or revokes the application. An `oauth_linked` platform player link is not that proof: it records no scope and can outlast the consent. Never give an age or a gender division to a client credentials token on the strength of a link. A player named by OPEN Code or through an Organizer's link has agreed to nothing here, so a partner gets neither field for them.
- **The consent text.** "See your OPEN player ID, age, and gender division, to check which events you can enter, whatever your OPEN privacy settings say." It names the player ID because the answer holds it and a platform may ask for this scope alone. The consent page and the linked apps list both show it.
- **Links made before this change.** An old token gets 403 `insufficient_scope`, and a refresh never adds a scope. The old Link Consent does not cover the new scope (ADR 0116), so the next request that names it opens the consent page. No token or consent is deleted.
- **Approval.** An application already approved for linking may ask for the new scope with no new review. The player still decides. The `submitter` Scope Set still holds every scope, but a client credentials token has no player, so it gets 403 `player_token_required`.
- **Who is never shared.** The partner sharing rule does not change: a removed birth year and month, a stored value under 13, and an Account with no Player all get the answer `GET /api/v1/me` gives, 403 `player_token_required`. An inactive Account gets 401. A player with only the gender division missing gets `gender_division` null and the age.
- **Nothing stored or logged.** The answer is `Cache-Control: no-store`. A read writes no Audit Event. The consent is already recorded, with its scopes, as `oauth_link.authorize`.
- **The sharing rules** a partner accepts at registration now say this. OPEN still never shares the birth year and month, the city or region, or the picture. No partner has to accept them again: the published Privacy Policy says OPEN has no partner apps yet.

### What does not change

- The data export holds no age. It already holds the birth year and month, and an age goes stale.
- No ranking, search result, or list shows an age or an age group (ADR 0074, ADR 0077).
- Rating reads for partners still return only singles and doubles, since a doubles category names the division.

### Order of work

The Privacy Policy (openpickleball/frontend#560) must change first, with notice to players. Today it says partners never see the gender division and other players never see an exact age. `PRIVACY_POLICY_VERSION` must match the published version in the same release (ADR 0026). Partners cannot use the operation until the consent page exists (openpickleball/frontend#520).

## Consequences

- An age changes once a year. A player or a platform that checks often learns the birth month and year within a year. Under ADR 0080 that happened only at 18, 35, 50, and 65. This change accepts it: a player can hide the age in OPEN's app, and a platform reads it only with the player's permission.
- For the same reason an age must never go into search, a ranking, or any other list, where one page would show it for many players at once.
- An existing adult who left the setting at "Signed-in players" now shows an exact age. That is why the policy goes first.
- A platform keeps what it read. Removing the app stops new reads only.
- After the player links, the platform may read the fields for as long as it refreshes its token, and a remembered consent gives it a new one without asking.

## Alternatives considered

- **Add both fields to `GET /api/v1/me` under `profile:read`.** Rejected: every existing link would gain them without the player being told.
- **Share them for every player a partner can name.** Rejected: those players agreed to nothing, and the batch lookup would list minors' ages in bulk.
- **Send a yes or no for an event's age limit.** Not chosen: the owner decided partners see the age, and OPEN does not hold a partner's event rules.
- **Rename `age_group_visibility`.** Rejected: it breaks the app and needs a migration, and changes nothing a player sees.
- **Keep `65+`.** Rejected by the owner: 50+ is the only age group.
