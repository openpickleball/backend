# 0100. The my matches filter lists each match under its one viewer state

- Status: Proposed
- Date: 2026-12-05

This answers issue #445. It amends [ADR 0072](0072-my-matches-state-filter.md) (the `show` filter's states overlap).

## Context

ADR 0072 let the `show` filter of `list_my_matches` list a match under every state it is in, so a held confirmed match was listed by `on-hold` and `confirmed`, and by `needs-you` when the player's team had not vouched for it. It left one state per match for later.

Since #423, every `MatchOut` carries one `viewer_state`: the first state, in the order voided, disputed, needs-you, on-hold, waiting, confirmed (`workflow.VIEWER_STATE_PRIORITY`), whose condition (`workflow._state_filter`) the match meets. The app shows it as the match's tag. With the overlapping filter, a player who picked On hold could see a row tagged "Needs your vouch".

## Decision

- **`show` filters on `viewer_state`.** Each value lists the player's matches whose `viewer_state` is that value. Several values combine as "any of". All six together list every match the player played in, each once. Without `show`, every match is listed, as before.
- **One rule.** `workflow.my_matches` filters on the `viewer_state` expression itself, in SQL. The filter and the tag cannot disagree, and a change to a state's condition or the order changes both.
- **The same query shape.** The expression is a `CASE` of column tests and subqueries, so paging, the order (newest first), the true `count`, and the query count stay as ADR 0072 set them.
- The values, their names, and the rest of ADR 0072 are unchanged.

## Consequences

- A match meeting several conditions is listed only under the first. A held confirmed match is no longer listed by `confirmed`; a pending match on hold whose team has confirmed it is listed by `on-hold`, not `waiting`; a disputed match on hold is listed by `disputed` only.
- `show=needs-you` now leaves out one more kind of row: a disputed match held as a possible duplicate that the player's team has not vouched for. Its tag is `disputed`, and the dispute is what the player sees. A count built from `show=needs-you` drops it too.
- Nothing else reads `my_matches`. The other lists (`awaiting-confirmation`, `disputes`, `holds`, `organizer-disputes`), the partner reads, `counted()`, and notifications use their own queries and are unchanged.
