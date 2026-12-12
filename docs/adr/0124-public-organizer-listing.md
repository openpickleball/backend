# 0124. The public Organizer listing on openpb.org

- Status: Proposed
- Date: 2026-12-10
- Amended by: [ADR 0129](0129-api-reference-page.md) (#578: a response that sets or deletes a cookie is `private`, never `public`)
- Amends: [ADR 0009](0009-personal-data.md) (who sees an Organizer's name), [ADR 0048](0048-account-deletion.md) (an Organizer left with no admin), [ADR 0050](0050-own-organizer-memberships.md) (the membership answer), and [ADR 0054](0054-organizer-self-service.md) (the admin operations)

This answers issue #539.

## Context

The openpb.org site wants to show which Organizers run events with OPEN. Until now an Organizer's name went only to its own members and staff (ADR 0050), because the name may be a person's (ADR 0009). The site is a static page on another origin, so it reads data from the browser, and `CORS_ALLOWED_ORIGINS` is empty.

The project owner decided on #539 (2026-12-10): only a verified Organizer can be listed; a listed Organizer that loses its verification leaves the listing; partner applications stay out of it.

## Decision

- **Consent.** `Organizer.listed` records an admin member's consent to show the Organizer's name and OPEN Code to anyone. It starts off. Only `apps.clubs.self_service.set_listing` turns it on or off; an unverify and Account deletion turn it off (below). A full `save()` never writes it, so a stale instance cannot list an Organizer again, and `save()` refuses to insert a new Organizer with it on, so a create or a copy cannot start listed. The admin shows it read-only.
- **Who may turn it on.** An admin member by the self-service rule (active, MFA, no New Member Hold), whose Player is 18 or older on the age limit date (ADR 0017), of a verified Organizer. Both are checked every time, even when it is already on. A Player under 18, no Player, or a removed birth year and month is 409 `listing_age`; an unverified Organizer is 409 `listing_unverified`. The texts are fixed. A name may be a person's, and a player aged 13 to 17 keeps stricter privacy (ADR 0097, ADR 0123), so only an adult may publish it.
- **Who may turn it off.** Any admin member, at any age and whatever the verification. Consent can always be taken back.
- **The toggle.** `PUT /api/v1/organizer/organizers/{code}/listing` (`set_organizer_listing`), body `{"listed": true|false}` (a JSON boolean). It follows ADR 0054's order: 403 `mfa_required` before any lookup, then one 404 for a match manager, a non-member, and an unknown code. No step-up: it changes no one's authority. It answers 200 with the membership. Each change records one `organizer.change` Audit Event with `listed` before and after; an unchanged value records nothing.
- **The public read.** `GET /api/v1/organizers/listing` (`list_listed_organizers`): no sign-in, only `ClientIPThrottle`, and `Cache-Control: public, max-age=300` on the 200 only (a 429 or an error answer is never publicly cached; since ADR 0129, a 200 that carries a cookie is `private`). It lists each Organizer that is listed and verified now, with its OPEN Code and name and nothing else, ordered by the name in lower case, then the OPEN Code. Nothing about match volume, evidence level, trial, or members changes the order or appears in it. There are no tiers or featured places (charter).
- **Verification.** The read filters on `verified_at`. An unverify that changes the status also turns `listed` off, in the same write under the Organizer lock, with one `organizer.change` event (actor the unverifying moderator) besides the unverify event. After a new verification an adult admin lists the Organizer again: a verification is a new review, so the consent given under the old one does not carry over (the owner's decision on #539, 2026-12-10, which replaced an earlier draft that kept the flag).
- **CORS.** A `check_request_enabled` receiver (`apps/clubs/cors.py`) allows exactly the listing path, for a GET or a preflight for a GET, from exactly `https://openpb.org` or `https://www.openpb.org` (`ORGANIZER_LISTING_ORIGINS`, fixed in settings, never from the environment). Those origins get no CORS header anywhere else, and `CORS_ALLOWED_ORIGINS` is unchanged. Credentials stay off (ADR 0040). The operation answers GET only; HEAD is a 405 with no CORS header.
- **Account deletion.** When removing the deleting Account's membership leaves an Organizer with no admin member, whether or not match managers remain, deletion clears `listed` under the Organizer lock it holds, with one `organizer.change` event: no admin remains who consents to the listing (the owner's decision on #539, 2026-12-10). The only-member case, where deletion also replaces the name (ADR 0048), is part of this. An Organizer that keeps another admin stays listed.
- **Membership answers.** `OrganizerMembershipOut` carries `listed`, so `list_my_organizers`, every self-service answer built on it, and the data export show it.
- **Partner applications.** Not listed, now or through this flag.

## Consequences

- An Organizer's name and OPEN Code become public data while it is listed and verified. The personal data inventory says so.
- A listed Organizer that is unverified and then verified again stays off the listing until an admin aged 18 or older lists it again.
- The public read is the second public operation, after the rating status. Like it, it must not go live before the client IP header check on #61 passes.
- The two origins are fixed in code. Another site needs a code change and a review, not a deployment setting.
