# 0175. A Club ranks its members

- Status: Proposed
- Date: 2026-12-29
- Amended by: [ADR 0176](0176-a-club-lists-its-matches.md) (#887: the limits that the ranking and the member list share count the Club's match list too)

This is the decision record for issue #886. It amends [ADR 0009](0009-personal-data.md) (a Club's ranking also shows who is in the Club), [ADR 0018](0018-player-search-by-display-name.md) (leaving search also leaves the rankings of the player's Clubs), [ADR 0030](0030-api-throttling.md) (two operations share one throttle), [ADR 0074](0074-player-rankings.md) (a second ranking operation), [ADR 0077](0077-leaving-rankings.md) (what leaving rankings covers, and its decision 5), and [ADR 0173](0173-players-join-clubs.md) (a Club shows more than who its members are).

## Context

Players in a Club want to see who plays best there. The Club page (openpickleball/frontend#993) needs that list.

Two things it needs exist already. ADR 0077 left Club rankings to a later issue and said that a new kind of ranking adds its own setting and its own filter in `ranking_candidates()`. ADR 0173 decided who a Club shows as its members: a player who shows their Clubs, is in player search, and has an active Account.

Each fact in the list can already be read. The member list has the names, and the rating lookup shows any player's rating to every signed-in Account. What is new is having them together, in order.

## Decision

`GET /api/v1/clubs/{code}/rankings` (`list_club_rankings`) lists a Club's members in one official rating, `singles` or `doubles`, best first. Any signed-in Account may ask. There is no partner access.

### Who is listed

A player is listed only when every ranking may list them (ADR 0074, ADR 0077) and the Club's member list shows them (ADR 0173).

- **Three settings must all be at signed-in players:** `ranking_visibility`, `club_visibility`, and `search_visibility`. Any one of them takes the player out. All three are locked before 18, so no player aged 13 to 17 is listed.
- **No setting of its own.** A player who does not want to be ranked has left rankings, and a player who does not want to be tied to a Club has hidden their Clubs. A fourth setting would only repeat one of these. This departs from ADR 0077 decision 5, which gives each new kind of ranking its own setting. Its own filter, in the one function, stays.
- **Nobody is ranked and missing from the member list.** Both use `visible_members()`, so they cannot disagree.
- **`area_ranking_visibility` and `city_region_visibility` are not read.** They cover the city on the player's profile. A Club is a group the player said they belong to, with a setting of its own.
- The answer is the same for every viewer, a Club admin and the player included. Nothing says that somebody was left out: no count, no "your rank", and no gap in the ranks.
- A change of a setting, leaving the Club, or a deactivated Account counts from the next request. Nothing is cached.

### The answer

- The entries, their order, shared ranks, the page size, and the depth are those of `list_rankings`. Ranks count only the players listed.
- **No minimum size.** An area ranking needs 5 players, because a small area shows where each one lives. The member list already shows who is in a small Club.
- A Club with nobody to list gets an empty list, whether it has no members or only members who are not shown.
- An unknown Club gets 404. So does one that OPEN moderators took down, except for its own admins.

### An operation of its own

It is not a `club` filter on `list_rankings`:

- The request is about one Club, so the Club is in the path, as in every other operation on a Club.
- An unknown Club has to be a 404, as in every other read of a Club.
- `region`, `city`, and `area_too_small` mean nothing for a Club.

### One budget with the member list

The ranking and the member list count in the same limits, 30 requests a minute and 300 a day together. Both hand out the names of a Club's members, so asking the two in turn must gain nothing.

## What can be worked out

Each of these is accepted.

- **A member left rankings.** A player in the member list whose established rating is in the rating lookup, but who is not in the Club's ranking, has left rankings. This holds only while the Club's ranking does not reach its depth (100 by default), since past it a player may just be rated lower. The ranking of everyone shows the same, but only for a player who would be in its top 100, so a Club's ranking shows it for more players. It tells that the player made a choice, and hides no value from anyone.
- **A home player left player search.** A player whose profile shows the Club as home club, and who is in the ranking of everyone but not in the Club's, has left search. ADR 0173 accepts this for the member list.
- **Changes over time.** Reading the ranking again and again shows who joined, left, or changed a setting, as the member list does (ADR 0173).
- **A few more names in one request.** A page has up to 25 names, and a page of the member list up to 20. They are only ranked members, only the first 100 in each rating, and out of the same budget. 25 and 100 are the defaults of `RANKING_PAGE_SIZE` and `RANKING_DEPTH`, so raising the page size for the ranking of everyone raises this too. Nobody gets a name that the member list does not have.
- **Ratings below the top 100 of everyone.** Such a player can now be found in a list with their rating. Every signed-in Account could already look that rating up.

## Consequences

- A player who left every ranking is in no Club's ranking either, with nothing more to do.
- A new rule about who a Club shows goes into `visible_members()`, and a new rule about who may be ranked goes into `ranking_candidates()`. The Club's ranking follows both.
- Percentiles and community charts do not change. They read `ranking_candidates()` with no Club.
- Players have to be told that a Club ranks its members, and the Privacy Policy has to say so, before the release. `docs/runbook.md` has both as conditions of the release.

## Alternatives considered

- **A setting for Club rankings.** Refused: see "No setting of its own".
- **List members who hide from player search.** Refused: the ranking would then name members that the member list leaves out.
- **Tell a player their own rank when they are not listed.** Refused, as in ADR 0074.
- **Say how many members are not ranked.** Refused: in a small Club that names them.
- **The limits of the ranking of everyone.** Refused: an Account could then read a Club's names from two budgets.
