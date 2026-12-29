# 0177. A Club's match list has the matches of its Events

- Status: Proposed
- Date: 2026-12-29

This is the decision record for issue #905. It amends [ADR 0176](0176-a-club-lists-its-matches.md) (which matches a Club lists; it left this for its own decision), [ADR 0147](0147-club-events-list.md) (the rule for which Events a Club shows also decides about matches), [ADR 0009](0009-personal-data.md) (more matches show who played where and when), [ADR 0173](0173-players-join-clubs.md) (what `club_visibility` covers), and [ADR 0021](0021-organizers-are-the-trusted-submitters.md) (what a Club takes back when it removes an Organizer's grant).

## Context

ADR 0176 gave a Club a list of its matches, but only of those that name the Club themselves. Only an app's submission can do that. A match from a CSV results file, a match an Organizer adds by hand, and an app's match sent with an Event but without `club` were never listed, even when their Event is at the Club. OPEN has no partner apps yet, so every list would be empty.

ADR 0176 left this for its own decision. The project owner decided it on 2026-12-29: count matches whose Event is at the Club, but only while the Club's list of Events shows that Event.

## Decision

`list_club_matches` lists a match when either is true:

- **The match names the Club itself** (`Match.club`), as before, whatever its Event.
- **The match names no Club, and its Event is one the Club's list of Events shows now.** The Event is at the Club, and its Organizer is verified, holds the Club's Club Organizer Grant, and has a member (ADR 0147).

Everything else in ADR 0176 stays, for both kinds: the match counts, every player in it shows their Clubs, has an active Account, and is known to be 18 or older today. The row, the page of 5, the shared limits, and the silence about what was left out stay too.

### One rule for the Events

`club_events()` in `apps/events/club_events.py` says which Events a Club shows. `list_club_events` and the match list both use it, on each request. So an Event that the Club's page leaves out never brings a match to it, and the two change together: when the Club removes the grant, when the Organizer loses its verification, and when its last member leaves. All of it comes back when the reason ends.

This gives a Club the say that ADR 0147 gave it over Events. It can take an Organizer's matches off its page by removing the grant, except those that name the Club themselves. Those keep the Event's name in their row, as ADR 0176 decided.

### A match that names one Club while its Event is at another

It is in the list of the Club it names, and not in the list of the Event's Club. So a match is in at most one Club's list.

- Every other response shows only the Club the match names (ADR 0053). The sender said where this match was played, and the match's own Club is more exact than its Event's.
- Listing it at both would tie the players to a second place that no match response shows, and that they may not have played at.
- It holds also while the Club it names is taken down. The match then shows on no Club's page, except to that Club's own admins.

## What can be worked out

ADR 0176 lists what its list gives away. The same holds here, for many more matches. Each of these is accepted.

- **Who played at a Club, and when, without knowing any of them.** This was true only of matches an app sent with the Club's name. Now it is true of nearly every match of an Event there, also for players who never sent a match themselves. Every one of these matches was already on the match list of each active player in it, with the Event's name and code, and the Club's list of Events has the same code. So the tie between the match and the Club is not new. Starting from the place is.
- **That somebody in a match hides their Clubs.** A player's own match list names the Event, and the Club's Events show that it is at the Club. So a viewer can tell that such a match is missing here. The reason can be a player who hides their Clubs, is under 18, has no birth year or month, or has an inactive or deleted Account. It can also be a hold, or that the match names another Club.
- **Which player it is, often.** Every player in a listed match shows their Clubs, is 18 or older, and has an active Account. So one listed match clears each player in it, for every other match. In singles the opponent is then the one who is left. In doubles too: when three players of a missing match are in listed ones, the fourth is left. An Event where the same people play each other many times makes this easy, and a player whose matches are all missing is plain to see. It never says which reason it is, so it does not prove that somebody is under 18. A match on hold points at a player in the same way, although nobody in it hides anything, and the player's own list does not tell others about the hold. ADR 0176 named this for singles only, and it was as true there of matches that name the Club.
- **That an Event was for young players.** An Event the Club shows, with matches on players' own lists and none here, hints that its players are under 18. Its name often says so already ("Junior League"), and players' own match lists show who played.
- **That a Club and an Organizer parted.** All the matches of an Organizer's Events can leave the list at once. Its Events leave the Club's page at the same moment, so the list of Events already showed this.

## Consequences

- A Club's list fills from the results Organizers send, with no partner app.
- Players have to be told this, and the Privacy Policy has to say it, before the release. `docs/runbook.md` has both as conditions of the release. The passage in the drafted version 32 says that only matches sent with the Club's name are listed, and that the lists stay empty until there are partner apps. That is no longer true.
- The player's own match list still names no Club for such a match. Nothing sets `Match.club` on it.
- The Event ids are read first, in a small query of their own. With 5,000 matches of 50 Events at one Club, 1,000 players, and 20,000 matches in all, a request took about 150 ms on a developer machine, and about 65 ms with Postgres' query compiling (JIT) off. The same matches naming the Club themselves took the same time. How much Postgres compiles depends on its own cost estimate, so a larger Club, or old table statistics, can still bring back the 1.2 s that ADR 0176 measured. No index is missing: `Match.event` and `Match.club` have one each.

## Alternatives considered

- **List a match at both Clubs.** Refused: see above.
- **Every Event at the Club, whatever the grant, verification, or members.** Refused: the match would name an Event that the Club's own page leaves out, and the Club could not take it off.
- **Set `Match.club` from the Event when a match is recorded.** Refused: the ledger would hold something the sender did not say, stored matches would need a change, and a removed grant would no longer take the matches off.
- **The Events as a subquery in the match query.** Refused: at the same size it raised Postgres' cost estimate enough to compile the whole query at full optimization, 2.0 s against 0.16 s for that query with the ids read first.
