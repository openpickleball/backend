# 0147. Signed-in players see a Club's Events, not who runs them

- Status: Proposed
- Amended by: [ADR 0171](0171-players-report-clubs-and-moderators-act-on-them.md) (#888: the Events of a Club that is taken down are a 404 for everyone but its own admins)
- Amended by: [ADR 0176](0176-a-club-lists-its-matches.md) (#887: a list of the Club's matches, "not built" below, is built, with its own rule for who is shown)
- Amended by: [ADR 0177](0177-a-clubs-match-list-has-its-events-matches.md) (#905: the rule for which Events are shown also decides which Events' matches the Club lists)
- Date: 2026-12-19

This answers issue #260.

## Context

A signed-in player can read a Club's profile (`get_club`, ADR 0055), but not what happens there. Until now an Event reached only its Organizer's members and whoever could see one of its matches (ADR 0053).

An Event belongs to an Organizer. An Organizer's name may be a person's name (ADR 0009). For an Organizer that is one person, its OPEN Code points to that person too.

## Decision

- **The operation.** `GET /api/v1/clubs/{code}/events` (`list_club_events`) lists a Club's Events. It needs sign-in only: no Club Role and no two-factor authentication, like `get_club`. There is no public read.
- **What is shown.** Each Event's OPEN Code, name, kind, start date, and end date. Nothing else.
- **No Organizer.** Neither the Organizer's name nor its OPEN Code is shown. The Privacy Policy (version 22) lists who sees an Organizer's OPEN Code, and "every signed-in player" is not on that list. A player can still learn the code from a match they can see (ADR 0053). Whether to show Organizer names here is an open question: the project owner has not decided it. Until then the code stays out with the name.
- **Which Events.** Only Events whose Organizer is verified now, its trial included, holds this Club's Club Organizer Grant now, and has at least one member now, in either role. The list says what a Club hosts, under the Club's name. A Club that removed its grant has no other way to take an Event off its page: a Club admin cannot change an Event. An unverified Organizer is one OPEN has not reviewed, or no longer trusts. An Organizer whose only member deleted their Account stays verified and granted (ADR 0048), but nobody is left to rename or delete its Events, and an Event's name may hold that person's name. Past, current, and future Events are all listed, newest start date first.
- **Nothing is hidden for good.** The rule is read on each request and changes no row. Verify, grant, or add a member again, and the Event is back. Recorded matches still show their Event and Club (ADR 0053).
- **The answer does not say what is missing.** `count` counts only the Events shown, and nothing says that others were left out. A player who saw an Event on a match can still notice that the list lacks it. That is accepted. An unknown or malformed Club code gets the usual 404. A Club with nothing to show gets an empty page.

## Consequences

- Every signed-in Account can now see an Event that has no match yet.
- An Event's name is free text. An Organizer can put a name in it, its own included. The inventory does not class it as an identifying field, and match viewers already see it.
- If the project owner decides to show Organizers, the Privacy Policy and the personal data inventory change first.

## Alternatives considered

- A list of the Club's matches: not built. Signed-in players can already read one active player's confirmed matches (ADR 0097), starting from that player. A list that starts from the place would show who plays where and when, players aged 13 to 17 included, without knowing any of them. That is a new view of personal data, so it needs its own decision and its own rule for matches with deleted or inactive players.
- A search for Clubs: not built. Issue #260 is about one Club's page, and a player reaches a Club by its OPEN Code.
- All of a Club's Events, whatever the grant, verification, or members: a Club could not take back its consent on its own page, and a deleted Account's Events would stay on it.
