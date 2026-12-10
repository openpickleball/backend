# 0124. The public Organizer listing on openpb.org

- Status: Proposed
- Date: 2026-12-10
- Amends: [ADR 0009](0009-personal-data.md) (who sees an Organizer's name), [ADR 0048](0048-account-deletion.md) (an only member's Organizer), [ADR 0050](0050-own-organizer-memberships.md) (the membership answer), and [ADR 0054](0054-organizer-self-service.md) (the admin operations)

This answers issue #539.

## Context

The openpb.org site wants to show which Organizers run events with OPEN. Until now an Organizer's name went only to its own members and staff (ADR 0050), because the name may be a person's (ADR 0009). The site is a static page on another origin, so it reads data from the browser, and `CORS_ALLOWED_ORIGINS` is empty.

The project owner decided on #539 (2026-12-10): only a verified Organizer can be listed; a listed Organizer that loses its verification leaves the listing; partner applications stay out of it.

## Decision

- **Consent.** `Organizer.listed` records an admin member's consent to show the Organizer's name and OPEN Code to anyone. It starts off. Only `apps.clubs.self_service.set_listing` turns it on or off, and Account deletion turns it off. A full `save()` never writes it, so a stale instance cannot list an Organizer again, and `save()` refuses to insert a new Organizer with it on, so a create or a copy cannot start listed. The admin shows it read-only.
- **Who may turn it on.** An admin member by the self-service rule (active, MFA, no New Member Hold), whose Player is 18 or older on the age limit date (ADR 0017), of a verified Organizer. Both are checked every time, even when it is already on. A Player under 18, no Player, or a removed birth year and month is 409 `listing_age`; an unverified Organizer is 409 `listing_unverified`. The texts are fixed. A name may be a person's, and a player aged 13 to 17 keeps stricter privacy (ADR 0097, ADR 0123), so only an adult may publish it.
- **Who may turn it off.** Any admin member, at any age and whatever the verification. Consent can always be taken back.
- **The toggle.** `PUT /api/v1/organizer/organizers/{code}/listing` (`set_organizer_listing`), body `{"listed": true|false}` (a JSON boolean). It follows ADR 0054's order: 403 `mfa_required` before any lookup, then one 404 for a match manager, a non-member, and an unknown code. No step-up: it changes no one's authority. It answers 200 with the membership. Each change records one `organizer.change` Audit Event with `listed` before and after; an unchanged value records nothing.
- **The public read.** `GET /api/v1/organizers/listing` (`list_listed_organizers`): no sign-in, only `ClientIPThrottle`, and `Cache-Control: public, max-age=300` on the 200 only (a 429 or an error answer is never publicly cached). It lists each Organizer that is listed and verified now, with its OPEN Code and name and nothing else, ordered by the name in lower case, then the OPEN Code. Nothing about match volume, evidence level, trial, or members changes the order or appears in it. There are no tiers or featured places (charter).
- **Verification.** The read filters on `verified_at`. An unverify keeps the flag, so the Organizer leaves the read, and comes back without a new opt-in if a moderator verifies it again. The flag records the admin's consent, which an unverify does not withdraw.
- **CORS.** A `check_request_enabled` receiver (`apps/clubs/cors.py`) allows exactly the listing path, for a GET or a preflight for a GET, from exactly `https://openpb.org` or `https://www.openpb.org` (`ORGANIZER_LISTING_ORIGINS`, fixed in settings, never from the environment). Those origins get no CORS header anywhere else, and `CORS_ALLOWED_ORIGINS` is unchanged. Credentials stay off (ADR 0040). The operation answers GET only; HEAD is a 405 with no CORS header.
- **Account deletion.** When the deleting Account was an Organizer's only member, deletion already treats the Organizer as that person and replaces its name (ADR 0048). It now also clears `listed`, under the Organizer lock it holds, with one `organizer.change` event. An Organizer with other members stays listed.
- **Membership answers.** `OrganizerMembershipOut` carries `listed`, so `list_my_organizers`, every self-service answer built on it, and the data export show it.
- **Partner applications.** Not listed, now or through this flag.

## Consequences

- An Organizer's name and OPEN Code become public data while it is listed and verified. The personal data inventory says so.
- A listed Organizer that is verified again appears again without a new opt-in. An admin who does not want that turns the listing off first.
- The public read is the second public operation, after the rating status. Like it, it must not go live before the client IP header check on #61 passes.
- The two origins are fixed in code. Another site needs a code change and a review, not a deployment setting.
