# 0083. Interim platform player links, confirmed by Organizers

- Status: Accepted
- Amended by: [ADR 0086](0086-partner-rating-reads.md) (#83: a rating lookup by platform player ID uses the links of an Organizer the caller names, which must own or grant the application) and [ADR 0115](0115-log-in-with-open.md) (#75: a player's own link beats an Organizer's link, which is marked superseded)
- Date: 2026-11-30
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: a response shows the platform player ID of a player aged 13 to 17 like an adult's)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md) (#553: `organizer_confirmed` links do not resolve on a direct match; only OPEN Codes and the app's own `oauth_linked` links do)

This answers issue #82, with the project owner's decisions on it (2026-11-30).

## Context

The first platform pilot needs to name OPEN players by the platform's own player IDs before Log in with OPEN (#75) exists. The open submission format (#80) already accepts `{"platform_player_id": "..."}` and resolves it through a `PlatformPlayerResolver`, which until now resolved none. Matching players by name or email causes mismatches, so a person who knows the players has to confirm each link. Identity linking is security-sensitive (hard rule 8), and the platform player ID is identifying personal data (ADR 0009).

Several Organizers can use one Partner Application: one owns it, and others are granted it (`OrganizerApplicationGrant`). A link counts only for the Events of the Organizer that made it. If links were unique per application, one Organizer could claim a platform player ID or a Player for every other Organizer on that application with a link they could neither see nor remove, and a 409 would tell a member whether another Organizer had already linked a given ID or Player.

## Decision

- A `PlatformPlayerLink` names one Partner Application, its platform player ID, one Player, a source, the Organizer whose member made it, who confirmed it, and when. Every other module reads and changes links only through `apps.platform_links.services`, so the interim links can be replaced later.
- A member (either role) of a verified Organizer, with two-factor authentication and no New Member Hold in force, makes and confirms links for an application the Organizer owns or granted. The member who made a link may also confirm it, so an Organizer with one member can link players. A confirm names the platform player ID the member checked, and a link with another ID is not confirmed. A member may remove a link at any time, verified or not. A Partner Application never makes or confirms one, and nothing matches players by name or email.
- An `organizer_confirmed` link is unique per application, Organizer, and platform player ID, and per application, Organizer, and Player. Each Organizer keeps its own links, so none can claim an ID or a Player for another, and a 409 tells nothing about another Organizer's links. Links are not shared across Organizers, so there is no staff removal path.
- An `oauth_linked` link (#75, which reuses the model) stays unique per application and platform player ID, and per application and Player.
- Only a confirmed link resolves, only for the Events of its own Organizer, and only to a Player whose Account is active. Any other platform player ID fails its match with `unmapped_player` (with an unknown Event, platform player IDs are not looked up, and `unknown_event` alone fails the match) at the reference's field path (such as `team_b.0`), with fixed text: no validation message repeats a submitted value. This replaces the issue's criterion "fails with an error naming that ID".
- A response to an application shows its platform player ID for a Player only from the Event's Organizer's confirmed links, and never for a player aged 13 to 17 or one whose birth year and month were removed.
- Each create, confirm, and removal records one Audit Event with the Player as target, and only the application's `client_id`, the Organizer's OPEN Code, the source, and whether the link is confirmed: never the platform player ID. Removing a link changes no Match.
- The player's data export lists their links, without who confirmed them (this amends ADR 0051: a new `platform_player_links` section, and `PlatformPlayerLink.confirmed_by` is a deliberate omission, since it is another Account). Account deletion deletes the Player's links under its Player lock, with no event of their own, and the Account of a member who confirmed a link that still exists is kept as a cleared row, as its Audit Events already require (this amends ADR 0048's "What goes").

## Consequences

- Two Organizers on one application may link the same platform player ID to different Players. A submission resolves it by the Event's Organizer, so each sees only its own.
- `resolve_submission` passes the resolver the Organizer of the Event it found, never one the caller picks, so a link of the Organizer that owns an application never resolves in the Event of an Organizer it granted the application to. The resolver does not check that the Organizer is still verified or still acts for the application: the partner endpoints (#32, #72) must run their authority check for the Event first.
- A confirmed link stays confirmed after the member who confirmed it leaves the Organizer or deletes their Account (project owner's decision, 2026-12-01, on #82).
- #75 decides which link wins when an `oauth_linked` link and an `organizer_confirmed` link name the same application and ID.
