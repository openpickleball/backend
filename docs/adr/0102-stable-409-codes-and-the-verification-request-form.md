# 0102. Stable codes for every 409, and the verification request form for its admins

- Status: Proposed
- Date: 2026-12-05
- Amended by: [ADR 0064](0064-organizer-and-application-vetting.md) (#674, 2026-12-18: the form holds two attestations, no longer `attests_no_players_under_13`)

This answers issue #470. It amends [ADR 0005](0005-api-versioning-and-error-format.md) (a 409's code), [ADR 0054](0054-organizer-self-service.md) and [ADR 0064](0064-organizer-and-application-vetting.md) (who reads the verification request's form).

## Context

The app is adding a way for a player to create an Organizer and ask for its verification. Three gaps made that harder than it needs to be.

- The Organizer's admins could not read the open request's form. To answer a moderator's question they send the whole form again with `update_organizer_verification_request`, so they had to type it all again, and another admin could not see what the first one sent.
- A domain check that is `not_run` could mean "not run yet" or "no website, so it never runs". The app could not tell, and could not show the full TXT record name.
- Every 409 other than a match's came back with the generic fallback code `conflict`. "Already verified", "a request is already open", "no open question", and the create limit differ only in their text, and the app could tell them apart only by which call it made or by matching the text.

Organizer verification is security-sensitive (hard rule 8). The form holds personal data: a website and event links that may name a person, a platform name, and a note.

## Decision

### The form, for the Organizer's admins

- `get_organizer_verification_request`, `check_organizer_verification_request`, and `update_organizer_verification_request` answer with `form` (`OrganizerVerificationFormOut`): the open request's `website` (empty when none), `event_links`, `events_per_month`, `matches_per_month`, `submission_method`, `platform_name`, `clubs` (the stored Club OPEN Codes of the Clubs that exist now, in stored order; a Club deleted since is left out, so the form sent back unchanged passes the Club check), `note`, and the three attestations (two since #674, ADR 0064 as amended), as stored now. The names are the request body's, so the app sends the form back with its changes. The stored codes of deleted Clubs stay for moderators: an update keeps each in its stored place and fills the other places with the form's codes in order, so the unchanged form changes nothing. The stored list never holds more than `CLUBS_MAX` codes: the form's codes always stay, and removed codes past the limit are dropped from the end of the stored order.
- They also answer `has_website` (the form names a website) and `website_host` (the stored website's host, from a pure parse of the stored URL in `apps/clubs` with the standard library only: the host of an `https` website, lowercased, one trailing dot dropped; null with no website, another scheme, an empty host, or an IP literal). The read never calls the outbound client, so it resolves nothing, sends nothing, and logs nothing. It is not a promise that the domain check accepts the host: the check applies its own rules when it runs.
- The audience does not change. These operations already answer only an admin member of the Organizer with MFA and no New Member Hold, after `_mfa_admin` and the admin check, which every other caller fails with the same 403 or 404 as before. The admins already read the request's domain token, check states, and the moderator's question. The form is theirs: an admin sent it, and any admin may replace it.
- Never in the answer: `statement`, `listing_results`, `accepted_evidence_level`, the requesting Account, a row id, or anything else only a moderator sees. `request_organizer_verification` still answers only the Organizer and the time. The Organizer's other members still see only `verification_requested`.

### A code for every 409

- Every 409 under `/api/v1/` carries one stable code in `ErrorResponse.code`, with its message unchanged. The codes are one `StrEnum`, `ConflictCode` in `config/conflicts.py`, each with a one-line description. That module imports nothing from `apps`, so any service may use it.
- A view raises `config.conflicts.Conflict(code, message)`, an `HttpError` the error handler reads the code from. A service's own conflict exception (`apps.clubs.self_service.Conflict`, `apps.partners.registration.Conflict`, `apps.platform_links.services.Conflict`) carries a `code`, and the view passes it on. A test refuses any `HttpError(409, ...)` in first-party code.
- The codes that existed before are kept stable on purpose, so no client that reads them breaks: a `MatchStateError` keeps `conflict` (ADR 0015), one code for every status, so it still never says which status refused the change, and a `DuplicateMatchError` keeps `duplicate_match` (ADR 0011). Only the 409s that answered the generic fallback got new codes. `conflict` is a `ConflictCode` member so the match operations list it, but no other 409 may use it, and a test pins both codes and which operations list `conflict`.
- One code per distinct reason, so a code says nothing the fixed message did not already say: `create_limit`, `name_locked`, `open_invites_limit`, `already_member`, `already_admin`, `last_admin`, `admin_account_refused`, `already_granted`, `already_verified`, `request_open`, `no_open_question`, `report_open`, `staff_deletion`, `event_locked`, `event_protected`, `event_not_saved`, `push_off`, `link_exists`, `application_revoked`, `application_suspended`, `scope_set_held`, `not_organizer_admin`, `organizer_changed`, and the kept `conflict` and `duplicate_match`.
- Each operation lists its 409's codes in the OpenAPI document as `x-error-codes` on the 409 response, through `conflict_responses()` in its `openapi_extra`. Building the document refuses a 409 that names no codes or an unknown one, codes on an operation without a 409 or on another status, and a 409 with a schema other than `ErrorResponse`. It adds each code's description to the 409's description.

## Consequences

- The app prefills the answer form and shows the TXT record name in full. A second admin sees what the first one sent.
- More of the form reaches more people than before: every admin with MFA of an Organizer, not only moderators and the submitting admin's export. The inventory says so.
- A client that read `conflict` or `duplicate_match` on a match operation reads the same code as before.
- A new 409 needs a `ConflictCode` and its description, and the operation must name it, or the document does not build.
- allauth's own 409s under `/_allauth/` keep allauth's format (ADR 0014).

## Alternatives considered

- **Return the form only to the admin who sent it.** Rejected: any admin may answer a question, and must see the form to change it.
- **A separate read operation for the form.** Rejected: the same audience reads the same request in the same answer, and a second call would need the same checks.
- **Keep `conflict` and add a second field for the reason.** Rejected: `code` is the field clients already switch on for every other error.
- **One code per raise site.** Rejected: the same reason raised in two places (the create limit for Organizers and Clubs) is one code, so a client handles it once.
- **Expose how many Organizers an Account may still create** (the issue's optional item). Not decided here: the 409 `create_limit` tells the app when the limit is reached.
