# 0176. A Club lists its matches

- Status: Proposed
- Date: 2026-12-29
- Amended by: [ADR 0177](0177-a-clubs-match-list-has-its-events-matches.md) (#905: a match that names no Club is listed too, while the Club's list of Events shows its Event)

This is the decision record for issue #887. It amends [ADR 0009](0009-personal-data.md) (a new view of who plays where and when, and a new use of the birth year and month), [ADR 0030](0030-api-throttling.md) (three operations share one throttle), [ADR 0053](0053-match-shows-event-organizer-and-club.md) (one list of matches shows the Event by name only, and no Organizer or Club), [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (one list of matches does follow a privacy setting), [ADR 0147](0147-club-events-list.md) (a list of a Club's matches is built after all), [ADR 0173](0173-players-join-clubs.md) (what `club_visibility` covers), and [ADR 0175](0175-a-club-ranks-its-members.md) (the shared limits count this list too).

## Context

The Club page (openpickleball/frontend#993) needs to show what is played at a Club.

ADR 0147 left this out. A signed-in player can already read one player's confirmed matches (ADR 0097), starting from that player. A list that starts from the place shows who plays where and when, without knowing any of them. ADR 0147 said that such a list needs its own decision, and its own rule for players aged 13 to 17 and for deleted or inactive players. This is that decision.

ADR 0173 has the setting it needs: `club_visibility`, with which a player shows or hides which Clubs they are tied to.

## Decision

`GET /api/v1/clubs/{code}/matches` (`list_club_matches`) lists the matches that name a Club, for any signed-in Account. There is no partner access.

### Which matches

A match is listed only when it names the Club, it counts, and every player in it may be shown.

- **It names the Club itself** (`Match.club`), as issue #887 asks. This is the Club that every other match response shows. A match of an Event at the Club that does not name the Club itself is not listed. Today only an app's submission can name a Club, and a correction keeps the one it had. So matches from a CSV results file, matches an Organizer adds by hand, and an app's matches sent without `club` are not in the list, even when their Event is at the Club.
- **It counts.** It is confirmed, and not on hold as a possible repeat. A match that was corrected is voided, so only its correction shows.
- **Every player shows their Clubs.** Each one has an active Account and `club_visibility` at signed-in players (`shows_clubs_q()`). One player who does not takes the whole match out, on either team. A deleted player hides their matches too.
- **Every player is known to be 18 or older today.** A player whose birth year or month is missing is not known to be an adult, so they take the match out too.

The rule is in one function, `club_matches()` in `apps/matches/club_matches.py`. It is read on each request, and nothing is cached. A change of a setting, an Account, a hold, or a birthday counts from the next request.

### Why the age is read as well

`club_visibility` cannot be widened before 18, so the setting alone should be enough. But the release before Club members (v0.3.0) does not know that lock. During a deploy, or after a rollback, it can store the setting as shown for a player aged 13 to 17, and it stays so until `repair_club_members` runs. This list says where and when somebody plays, so it must not depend on a command having run.

- **Here, not in `shows_clubs_q()`.** That rule is an SQL condition, and the birth year and month are encrypted, so SQL cannot compare them. Its other caller, the member list, does not need the age: it also needs `search_visibility`, which every release locks before 18.
- **The age is today's.** A match played at 17 is listed once the player is 18 and shows their Clubs. No birthday changes a list by itself, because the setting starts private for a player who joined before 18 and stays so until they change it. The exception is a setting v0.3.0 stored as shown and nobody repaired before the birthday.

### Matches played there, not members

`search_visibility` is not read. The list starts from matches and has no name search. So a player who left player search, or who never joined the Club, can be in its matches.

### What a row shows

The match's OPEN Code, format, date, scoring, teams (each player's OPEN Code and display name), games, and the Event's name.

- **The Event by name only.** The Organizer is not shown, by name or by OPEN Code, for the reason in ADR 0147: for an Organizer that is one person, the code points to that person. The Event's own code is left out too, since nothing here opens it.
- **An Event that is not in the Club's list of Events can still be named.** `list_club_events` leaves out an Event whose Organizer lost its verification, the Club's grant, or its last member (ADR 0147). Its matches stay here, with its name. An app can also send a match that names this Club under an Event at another Club, which this Club's Events never listed. Both are accepted. A recorded match keeps naming its Event everywhere (ADR 0053, ADR 0147), every signed-in player sees the same name on a player's match list, and an Event's name is not classed as an identifying field. The cost is that such a name may hold a person's name, also of somebody whose Account is deleted, and that a Club that removed its grant does not take the Event's name off its matches.
- **Nothing else.** Not who sent the match or which app did, when it was recorded, its place name, a rating change, or anything about the viewer. So the answer is the same for everyone, a player in the match and a Club admin included.
- **Nothing says that a match was left out.** `count` counts only the listed matches, pages are full, and offsets run over the listed matches. A Club with nothing to show gets an empty page.
- An unknown Club gets 404. So does one that OPEN moderators took down, except for its own admins.

### One budget, and small pages

The list counts in the limits of the member list and the ranking, 30 requests a minute and 300 a day for the three together. A match names its players, so asking the three in turn must gain nothing.

A page has at most 5 matches. Five doubles matches name at most 20 players, which is one page of the member list. So no request gives more names than a request for members does. The 5 is worked out from the member list's page size in code.

## What can be worked out

Each of these is accepted. The project owner accepted the first on 2026-12-28.

- **Somebody in a match hides their Clubs.** A player's own match list (ADR 0097) shows confirmed matches with the Club's name. One that is missing here may have a player who hides their Clubs. In singles, for a viewer who knows that one of the two shows theirs, that can only be the opponent. A match can also be missing because a player is under 18, has no birth year or month, or has an inactive or deleted Account, or because it is on hold as a possible repeat (a player's own list shows held matches to others). Nothing says which.
- **A player left player search.** A player who is in the matches here, whose profile shows this Club as home club, and who is not in the member list, has left search. ADR 0173 accepts this for the profile and the member list.
- **Changes over time.** Reading the list or its `count` again and again shows that a match came or went.
- **After a rollback to v0.3.0, a player may be under 18.** Until `repair_club_members` runs, a player whose profile shows their home club, but whose matches that name the Club are missing here, may be aged 13 to 17.

## Consequences

- Players have to be told that a Club lists its matches and that `club_visibility` takes them out, and the Privacy Policy has to say so, before the release. `docs/runbook.md` has both as conditions of the release.
- `club_visibility` now does more than its name says: it also decides about matches at a Club the player never joined. Its description says so.
- One player's choice takes a match off the page for the other players in it too. It stays on each player's own match list.
- Each request reads the lineups of all the Club's listable matches and decrypts the birth year and month of every player in them. With 5,000 matches and 1,000 players at one Club that took about 60 ms on a developer machine, and 1.2 s when Postgres compiled the hold rule's query first (JIT). No index helps. If a Club grows far past that, the rule needs a stored result, which must still follow every change at once.

## Alternatives considered

- **Hide only the player's name in the row.** Refused: the row would say that somebody was hidden, and the other names and the player's own list would say who.
- **A Club filter on a player's match list.** Refused: it starts from a player, so it does not answer what is played at the Club.
- **Count the Event's Club too.** Not built here. A match response names only the match's own Club, so nothing on a player's page ties such a match to this Club (only looking its Event up in the Club's Events does), and this list would show something new. It would also bring in the matches from results files. It can be added later, with its own decision.
- **`MatchOut`, the row of every other match list.** Refused: it always names the Event's Organizer by OPEN Code, and most of its fields are about the viewer.
- **The Account throttle.** Refused: an Account could then read the names of players at a Club from a second, larger budget.
- **Pages of 20.** Refused: 20 doubles matches can name 80 players in one request.
- **The age in the shared rule.** Refused: see "Why the age is read as well".
- **Store whether a player is an adult.** Refused: it would be one more stored fact about age (ADR 0009), and wrong from the birthday until something updates it.
