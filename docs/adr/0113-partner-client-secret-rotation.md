# 0113. Partners rotate their own client secret, with a short overlap

- Status: Accepted
- Amended by: [ADR 0115](0115-log-in-with-open.md) (#75: the matched-hash recheck runs for every grant, and a request that matched no hash gets no token)
- Amended by: [ADR 0185](0185-suspend-an-application-when-its-owner-stops-being-an-admin.md) (the owner of an Organizer's application rotates and revokes only while it is an admin there)
- Date: 2026-12-06

This answers issue #118, split from #29.

## Context

A Partner Application gets one client secret at registration. OPEN stores only its hash and shows it once (ADR 0010, ADR 0064). Until now a partner whose secret leaked, or who rotates secrets on a schedule, had to ask a moderator to suspend or revoke the application and then register a new one. That means downtime and waiting for a person.

django-oauth-toolkit keeps one secret per application. A rotation with no downtime needs the old secret to keep working for a while, so the partner can deploy the new one first.

## Decision

- **Who.** Only the application's owner (`user`), with two-factor authentication and a recent two-factor step (`require_step_up`, ADR 0057's order: MFA, then the step, then any lookup). Another Account's or an unknown `client_id` is a 404. A revoked application is refused (409 `application_revoked`). A suspended or unapproved one may rotate: a suspension may be the answer to a leaked secret.
- **Rotate.** `POST /api/v1/me/partner-applications/{client_id}/client-secret` makes a new secret with django-oauth-toolkit's generator, stores its hash, and returns it once, with `Cache-Control: no-store`. It is never shown again. The old secret's stored hash moves to `previous_client_secret` with an end time, `previous_client_secret_expires_at`, `PARTNER_CLIENT_SECRET_OVERLAP_HOURS` (default 24) ahead. 0 ends the old secret at once. Rotation ends no token: tokens are not tied to a secret, and the partner keeps working while it deploys the new one.
- **Only one previous secret.** A rotation during an overlap makes the current secret the previous one and ends the older one at once. A retried call after a lost answer therefore ends the secret still in use; the operation's text says so.
- **Revoke the previous secret.** `DELETE /api/v1/me/partner-applications/{client_id}/previous-client-secret` clears the previous secret at once and ends every token of the application through `apps.partners.approval.revoke_tokens`, under the application's row lock, in one transaction. A token cannot say which secret got it, so this ends tokens got with the new secret too; the partner asks for a new one. With no previous secret still in its overlap, it is 409 `no_previous_secret` and changes nothing.
- **The token endpoint.** OPEN's validator accepts the previous secret only while its end time is in the future, only through Django's `check_password` against a stored value `identify_hasher` recognizes (never a plain-text compare), and only for the application the request loaded. django-oauth-toolkit reads the application without a lock before its slow hash check. So before a token is stored, OPEN reads the row again `FOR KEY SHARE`. That lock waits for a rotation or revocation in progress, and token requests do not block each other with it. The hash the request matched must still be the current secret or the live previous one. Otherwise the answer is 401 `invalid_client` and nothing is stored, so a request whose secret stopped working while it ran gets no token. The revoke endpoint (`/oauth/revoke_token/`) authenticates clients the same way, so the old secret can also revoke tokens during the overlap.
- **Audit.** Each rotation records `oauth_app.secret_rotate` and each revocation `oauth_app.secret_revoke`, with the owner as actor. They hold only the overlap's end (`overlap_ends_at`; `record_event` redacts any key that names a secret) and, for the revocation, `credentials_ended`. Never a secret or a hash.
- **Saves.** A full `save()` never writes the two new fields, so a stale admin form cannot bring back a revoked previous secret, and a new application cannot start with them set. A check constraint keeps them together.

## Consequences

- Partners rotate without downtime and without a moderator. A leaked secret is ended by a rotation followed by a revocation of the previous secret.
- The expired hash stays on the row, unused, until the next rotation or a revocation replaces or clears it.
- During an overlap a wrong secret costs two hash checks instead of one. The token endpoint's throttle (ADR 0068) bounds it.
- A suspension, unsuspension, revocation, or Account deletion leaves an open overlap as it is. A suspended application gets no token, but if it is unsuspended inside the overlap its previous secret works again until the overlap ends, unless the owner revoked it.
- With `PARTNER_CLIENT_SECRET_OVERLAP_HOURS` set to 0 there is never a previous secret to revoke, so a rotation alone cannot end tokens already got with a leaked secret; they last at most `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS`, or a moderator suspends the application. The default overlap avoids this.
- During a deploy, instances still running the earlier code do not know the previous secret, so an old secret may be refused on them until they are replaced.

## Alternatives not chosen

- **End every token at rotation.** Simpler, but it turns every scheduled rotation into a short outage, which the issue rules out.
- **Refuse a rotation during an overlap.** Safer against a retried call, but it would leave an owner whose new secret leaked with no way to replace it until the overlap ends (a day by default).
- **Several previous secrets.** More state and more hash checks for no need the issue names.
