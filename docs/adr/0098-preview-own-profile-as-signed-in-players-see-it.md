# 0098. A player previews their own profile as other signed-in players see it

- Status: Proposed
- Date: 2026-12-05
- Amended by: [ADR 0079](0079-peak-ratings.md) (#174: `get_player_peak_ratings` takes `view_as` too, so there are eight reads)

This answers issue #440. It amends [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md), [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md), [ADR 0078](0078-partner-records-and-head-to-head.md), [ADR 0015](0015-first-party-match-endpoints.md), and [ADR 0080](0080-profile-age-group-and-gender-division.md), each of which describes one of the reads that gains the option.

## Context

What another signed-in player sees of a player is layered. Each profile detail follows its own setting, the doubles category ratings follow `gender_division_visibility` (ADR 0097), stats and records follow `stats_visibility`, a history item names its match only in some cases (ADR 0073), and players aged 13 to 17 start with every remaining setting at the most private level. A player who wants to check what their settings show had no way to see it. If the app rebuilt these rules to draw a preview, it could drift from the backend and tell a player something false.

The project owner decided on #440 (2026-12-01): build it in v0.1, as an option on the existing reads, with no Audit Event, and a head-to-head preview that shows what a player who played none of the matches sees.

## Decision

- **One option on each read.** `view_as=signed_in` is an optional query option on `get_player`, `get_player_ratings`, `list_player_rating_history`, `get_player_stats`, `list_player_partner_stats`, `get_player_head_to_head`, and `list_player_matches`. `signed_in` is its only value. Without it, every read answers as before. There is no separate preview endpoint.
- **Only for the caller's own code.** The option is accepted only when `{code}` is the signed-in Account's own Player. Any other well-formed code (another player's, an unknown one, or any code from an Account with no Player) gets a fixed 422 on `query.view_as` with item code `not_own_player`. It is decided from the request and the caller's own Player alone, before the code is looked up, so it is the same whether or not a record has the code (CLAUDE.md, API: another input's 422 comes before the lookup). A malformed code is still the 404 every code path gives. Signed-out requests get the same 401 as before.
- **The same code path, with another viewer.** A preview runs the read's own view code with a stand-in viewer in place of the caller: an active Account that is not the player's, has no Player, and plays in none of the matches. It is an unsaved Account with row id 0, which no Account ever has, so every check that compares the viewer with a player, a participant, or an Organizer finds nothing. The answer is what any other signed-in, active Account with no part in the player's matches gets, under ADR 0097's rules, every remaining setting, and the rules for players aged 13 to 17. Nothing is copied, so the preview cannot drift from the real view, and it never shows more than that view.
- **Head-to-head.** In a preview of `get_player_head_to_head`, the caller's own Player is `{code}`, and the record shows what a third party sees: it appears only while both players' `stats_visibility` allow it, and otherwise the preview gets the same 404 a third party gets. The opponent may be any player.
- **No Audit Event.** A preview reads the player's own data and changes nothing, so nothing is recorded, as for the reads themselves.

## Consequences

- The PWA can link "Preview your profile" to the player's own profile page with `view_as=signed_in` on each read, and show exactly what others get.
- A change to any of the seven reads' rules changes the preview with it.
- A preview answers like a player who played none of the matches. The opponent in a head-to-head record sees it whatever the settings (ADR 0078); the preview does not show that view.
- The stand-in Account must never be saved or passed to code that writes. The seven reads only read.

## Alternatives considered

- **One preview endpoint that returns the whole profile.** Rejected by the owner: it would need its own response shape and could drift from the reads the app already uses.
- **Copy the rules into a preview function.** Rejected: the purpose is that the preview cannot drift from what others see.
- **The unknown-code 404 for another player's code.** Rejected: the 404 rule is for an actor refused a record. Here the option, not the record, is refused, and a fixed 422 with a stable item code tells the app what went wrong without revealing whether the code exists.
- **Record previews in the audit log.** Rejected by the owner: a preview changes nothing.
