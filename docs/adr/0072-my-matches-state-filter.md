# 0072. One list of a player's own matches, filtered by states from their side

- Status: Accepted
- Date: 2026-11-29
- Amended by: [ADR 0100](0100-my-matches-filter-on-viewer-state.md) (each `show` value lists only the matches whose one `viewer_state` it is, so the states no longer overlap in the list)
- Amended by: #647, [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md) (`needs-you` also covers a confirmed self-reported match that nobody on your team has confirmed, since it is rated only once each team has)

This answers issue #338.

## Context

The app shows a player's matches with filter pills the player can combine, such as "Needs you" and "Disputed" together. Before this, the backend had a match history with no filter and three separate lists for the signed-in player: the matches awaiting their confirmation, their disputes, and the holds they may vouch for. Each was paged on its own. To combine them, the app had to read each list in full and merge them in the browser. No list picked out the matches waiting for the other team.

The states the app needs depend on who is looking. The same pending match needs one team's confirmation and is waiting on the other, so a plain status filter is not enough.

## Decision

- **A new operation.** `GET /api/v1/me/matches` (`list_my_matches`, on `apps/matches/api.py`'s `me_router`) lists the matches the signed-in Account's Player played in, newest first. It is paged with `limit` and `offset` and has a true `count` (`MatchHistoryPagination`). It lists the same matches as the player's own history, so it never widens who sees a match. An Account with no Player gets an empty page. The history and the other `/api/v1/me/matches/...` lists stay as they are.
- **A repeatable `show` filter.** Its values (`workflow.MyMatchState`) are the states from the viewer's side:
  - `needs-you`: the match is pending and nobody on the viewer's team has confirmed it (`workflow.awaiting_confirmation`). Or it is not voided and has the player vouch level (a self-reported match or a trial match). Then on at least one open possible duplicate flag that holds it, nobody on the viewer's team has vouched for it. That is the SQL form of `not vouched_at_own_level`.
  - `waiting`: pending, and the viewer's team has confirmed it.
  - `on-hold`: not voided, and an open possible duplicate flag holds it, whoever may vouch for it.
  - `disputed`, `confirmed`, and `voided`: the match's status.
- **States overlap, and values combine as "any of".** A held confirmed match is both `confirmed` and `on-hold`. Each match is listed once, and `count` counts matches. Without `show`, every match is listed.
- **In SQL.** `workflow.my_matches` builds one query: the join on participants (one row per match) and a column test or subquery for each state. Nothing is read into Python to merge, so the number of queries does not grow with the number of matches or flags.
- **Only the player's own matches.** Holds that an Organizer member may vouch for, on matches they did not play in, stay in `list_my_holds` only.

## Consequences

- The app reads one list for any mix of pills. `needs-you` alone counts what the player must do on their own matches. It leaves out two kinds of rows that `list_my_holds` shows: holds the player's team has already vouched for, and the Organizer-level holds a member may vouch for. A count built from that list can be higher unless the app drops both.
- A player now sees that a hold keeps an Event match they played in from counting, which no response or notice showed them before. The other match of the flag is still never named (#270, CLAUDE.md "API").
- Because the states overlap, this filter cannot give a badge one state per match. The later proposal on #338, one exclusive viewer state on every match with a priority order, is not decided here.
- A future change to who confirms or vouches must keep `awaiting_confirmation`, `vouched_at_own_level`, and `my_matches` in agreement. A test compares the SQL vouch rule with `vouched_at_own_level`.
