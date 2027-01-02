# 0173. Players join Clubs, and a Club lists its members

- Status: Proposed
- Date: 2026-12-28
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `CLUB_MEMBERS_ENABLED` is gone and Club members are always on; `repair_club_members` replaces `prepare_club_members` and does only what its `--after-launch` did)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: `visible_members()` also decides who is in the Club's ranking, and the member list's limits count both)
- Amended by: [ADR 0176](0176-a-club-lists-its-matches.md) (#887: `club_visibility` also decides whether a Club lists the matches of the player that name it, member or not; the member list's limits count that list too)
- Amended by: [ADR 0177](0177-a-clubs-match-list-has-its-events-matches.md) (#905: `club_visibility` also decides about the matches of the Events a Club shows, when they name no Club)

This is the decision record for issue #884. It amends [ADR 0009](0009-personal-data.md) (which Clubs a player is in is identifying personal data), [ADR 0018](0018-player-search-by-display-name.md) (a Club's member list also finds players by name), [ADR 0030](0030-api-throttling.md) (the member list has its own limits), [ADR 0048](0048-account-deletion.md) (deletion removes memberships), [ADR 0051](0051-player-data-export.md) (the export lists them), [ADR 0055](0055-club-self-service.md) (members and home players do not stop a rename), [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (one more setting locked before 18, and a new name for `home_club_visibility`), and [ADR 0171](0171-players-report-clubs-and-moderators-act-on-them.md) (what a take down does to memberships).

## Context

A player could name one home club and nothing else. The Club page (openpickleball/frontend#993) needs members, and the Club rankings (#886) and matches (#887) need to know who belongs to a Club.

A member list is new information. A profile says where one player plays. A list hands out who plays at a place, in bulk, and it can be searched by name.

The maintainer approved four answers on 2026-12-28:

1. A player aged 13 to 17 cannot show their Clubs before 18.
2. The member list, its search, and the member count also leave out players who hide from player search.
3. Setting a home club that the player has not joined joins it, within the limit.
4. One new setting, `club_visibility`, replaces `home_club_visibility` and starts from each player's current value. Players are told before the change takes effect.

## Decision

### Membership

- A **Club Membership** is the player's own word. Nobody approves it. It gives no right over a match, and it is not a Club Role.
- A player is in at most 10 Clubs. The 11th join is refused with 409 `club_limit`.
- Joining a Club twice gets the same answer, and leaving one always gets 204, so an app can safely repeat either.
- The home club is always one of the player's Clubs. Choosing one joins it, and past the limit it is refused with a 422 that changes nothing. Leaving it clears it. Removing the home club keeps the membership.
- Members and home players no longer stop a Club admin from renaming the Club. An Event, a match, or a moderator's rename still does.

### Who is shown

One rule in `apps/players/memberships.py` decides the member list, its search, and the member count: an active Account, `club_visibility` at signed-in players, and `search_visibility` at signed-in players.

- The answer is the same for every viewer, a Club admin and the player included. Nothing says that somebody was left out.
- The list gives each member's OPEN Code and display name only, by name and then OPEN Code.
- The list and its search share player search's limits, 30 requests a minute and 300 a day, in counters of their own. Paging through the list gives the same names as searching it.
- The player's own Clubs are at `GET /api/v1/me/clubs`, for them alone.

### The setting

`club_visibility` covers the home club on the profile and the member lists. It has the lock before 18 that `search_visibility` has.

- **One stored value.** The new name is a rename in Django's state only. The database column is still `home_club_visibility`, so no choice is copied, the release before this one keeps working on the same value, and a rollback loses no choice of who sees a player's Clubs. A later release may rename the column.
- **Two names in the API.** Both are returned and accepted, and always agree. Sending both with different values is a 422: taking the one that changed could show a player's Clubs after an app read an old value, and an app sends one name at a time. `home_club_visibility` is deprecated, and leaves the API no sooner than one release after the app moved to the new name.

### The migration

- Each player with a home club becomes a member of it. The time joined is when the migration ran, because OPEN does not know when the player chose the Club.
- A player aged 13 to 17 who showed their home club becomes private. Nobody else's visibility changes.

### Its own switch

`CLUB_MEMBERS_ENABLED` is off in production until someone sets it. Unset, it is on only with DEBUG on. Players have to be told before a member list shows them, so merging and deploying this must show nothing new about anyone.

While it is off, there is no member list and no member count, and nobody can join a Club except by choosing a home club. A player can still see and leave their own Clubs. Changing or removing the home club then also ends the membership of the earlier one. The app offers no way to manage Clubs yet, so earlier home clubs would pile up, fill the limit, and list the player there on the day the switch is turned on.

To turn it on in production, in this order:

1. Release the app with the Club page and the new setting's text.
2. Publish the Privacy Policy that describes Club memberships, the member list, and what `club_visibility` covers, and raise `PRIVACY_POLICY_VERSION`, so players are asked to accept it.
3. Tell players, and give them time to change the setting.
4. Run `manage.py prepare_club_members --dry-run`, then `manage.py prepare_club_members`. It must run before the switch is first turned on, and never after (see below).
5. Set `CLUB_MEMBERS_ENABLED=true` in the app's variables.

Step 4 is needed after a normal deploy too, not only after a rollback. For some minutes of a deploy, the release before this one runs on the new database. It changes home clubs and deletes Accounts without touching memberships, and lets players aged 13 to 17 show their home club. The command puts the stored rows back in the state the migration left them in:

- It removes every membership that is not of the player's current home club.
- It adds the missing membership of a home club.
- It hides the Clubs of players aged 13 to 17.

It prints counts only, can run again, and records no Audit Event, like the migration. Once the switch has been on, players may have joined Clubs on purpose, and it would remove those. So it refuses while the switch is on. If the switch was ever on, `--after-launch` does only what is right at any time: it removes the memberships of deleted players, and hides the Clubs of players aged 13 to 17.

### A Club that is taken down

- Nobody can join it: a join gets the 404 of an unknown Club, for its own admins too.
- Its memberships are kept, but do not count toward a player's 10, and the player's own list leaves the Club out without saying why.
- A player can still leave it by its OPEN Code.
- Putting it back restores its memberships, even when that takes a player past 10. They cannot join another Club until they are under the limit.

## Consequences

- **A player who hides from search can be noticed.** They keep their home club on their profile, but are not in that Club's list. Comparing the two shows that they left search. Accepted.
- **A list can be compared over time**, which shows who joined, left, or changed a setting. Accepted.
- **For the few minutes of the deploy,** the release before this one can still widen the setting of a player aged 13 to 17. It then shows their home club on their profile, which is no more than it shows today, and no member list, because the switch is off. Step 4 above hides it again.
- **The release before this one does not know memberships.** After a rollback it leaves rows that `prepare_club_members` puts right, and it cannot delete a Club or some Accounts until this release runs again. `docs/runbook.md` has the effects and the steps.
- Deleting a Club deletes its memberships and clears it as home club. The admin locks the Club's players first, so the delete never deadlocks with a player who is leaving.
- An Audit Event says that a player's `clubs` changed, never which Club.

## Alternatives considered

- **Keep `home_club_visibility` for all of it.** Refused: the name would not say what it covers.
- **A second setting, hidden until the player turns it on.** Refused: member lists would start empty, and one setting should cover all of a player's Clubs.
- **Copy the setting to a new column.** Refused: two columns can disagree, and the release before this one would write only the old one.
- **Tell a Club's admins how many members are hidden.** Refused: with a small Club that names them.
- **Approval or invites.** Not here. A membership gives no rights, so there is nothing to approve.
