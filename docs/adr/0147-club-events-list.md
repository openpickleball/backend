# 0147. Signed-in players see a Club's Events, not who runs them

- Status: Proposed
- Date: 2026-12-20

This answers issue #260.

## Context

A signed-in player can read a Club's profile (`get_club`, ADR 0055), but not what happens there. Until now an Event reached only its Organizer's members and whoever could see one of its matches (ADR 0053).

An Event belongs to an Organizer. An Organizer's name may be a person's name (ADR 0009). For an Organizer that is one person, its OPEN Code points to that person too.

## Decision

- **The operation.** `GET /api/v1/clubs/{code}/events` (`list_club_events`) lists a Club's Events. It needs sign-in only: no Club Role and no two-factor authentication, like `get_club`. There is no public read.
- **What is shown.** Each Event's OPEN Code, name, kind, start date, and end date. Nothing else.
- **No Organizer.** Neither the Organizer's name nor its OPEN Code is shown. The Privacy Policy (version 22) lists who sees an Organizer's OPEN Code, and "every signed-in player" is not on that list. Whether to show Organizer names here is an open question: the project owner has not decided it. Until then the code stays out with the name.
- **Which Events.** Only Events whose Organizer is verified now, its trial included, and holds this Club's Club Organizer Grant now. The list says what a Club hosts, under the Club's name. A Club that removed its grant has no other way to take an Event off its page, because an Event with matches keeps its Club. An unverified Organizer is one OPEN has not reviewed, or no longer trusts. Past, current, and future Events are all listed, newest start date first.
- **Nothing is hidden for good.** The rule is read on each request and changes no row. Verify or grant again, and the Event is back. Recorded matches still show their Event and Club (ADR 0053).
- **No hint.** `count` counts only the Events shown, and the answer never says that others were left out. An unknown or malformed Club code gets the usual 404. A Club with nothing to show gets an empty page.

## Consequences

- Every signed-in Account can now see an Event that has no match yet.
- An Event's name is free text. An Organizer can put a name in it, its own included. The inventory does not class it as an identifying field, and match viewers already see it.
- If the project owner decides to show Organizers, the Privacy Policy and the personal data inventory change first.

## Alternatives considered

- A list of the Club's matches: not built. A match shows every participant, and each has their own match history visibility. A list would have to pass every participant's setting, and the rules for unconfirmed matches and deleted or inactive players. Its paging and count could still hint at the matches left out.
- A search for Clubs: not built. Issue #260 is about one Club's page, and a player reaches a Club by its OPEN Code.
- All of a Club's Events, whatever the grant or verification: a Club could not take back its consent on its own page.
