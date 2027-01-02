# 0081. Tell the old address when the login email changes

- Status: Accepted
- Date: 2026-11-29
- Amended by: [ADR 0182](0182-email-players-when-their-sign-in-methods-change.md) (OPEN also emails the player when the password or a sign-in method changes, from its own template; `ACCOUNT_EMAIL_NOTIFICATIONS` stays off)

This answers issue #420.

## Context

An Account's email is its login. Someone who gets into an Account (a stolen session, or a device left signed in) can add a new address through allauth's headless flow (`account/email`), confirm it from their own mailbox, and so take the login away from the player. Until now nothing told the old address. allauth can send its own `email_changed` notice, but OPEN keeps `ACCOUNT_EMAIL_NOTIFICATIONS` off: it would also send password, MFA, and email-deleted notices from allauth's default templates, which OPEN has not written (see Email). Staff can also change an Account's email in the admin, which allauth's notice would not cover.

## Decision

The maintainer made these decisions on #420.

1. **OPEN sends only the email change notice, from its own templates.** `ACCOUNT_EMAIL_NOTIFICATIONS` stays off, so no other allauth notice goes out, and the test that pins it stays. `User.save()` registers the notice (`apps.accounts.email_change.send_email_change_notice`) as a `transaction.on_commit` callback whenever a save changes `email`, so allauth's change of address, the admin, and any other code that saves the Account all send it, and a rolled back change sends nothing. It is queued through `queue_email()` with the template `accounts/email/email_changed`. A failure is logged with the error class only and never fails the change. Turning `ACCOUNT_EMAIL_NOTIFICATIONS` on later would send allauth's notice too, so two emails: that change must drop one of them.
2. **Confirming a new login address does not end the Account's sessions or app tokens.** The player who made the change stays signed in on their other devices, and so would an attacker who already holds a session: ending sessions would not stop them, because they choose when to confirm, and the notice gives the real player a way to act (contact OPEN, who can end the sessions and restore the address). Ending every session on each change of address would also sign a player out of every device for an ordinary update. A test pins that the other sessions stay.
3. **A staff change in the admin also notifies the old address.** The rule lives in `User.save()`, so it covers every path that saves the Account.
4. **The notice names neither address and holds no link.** It states the time of the change in UTC to the minute, that the old address no longer signs in to the Account, that nothing is needed if the player made the change, and, if not, to contact OPEN at the security contact. The contact is shown as plain text: the address of `SECURITY_TXT_CONTACT` when it is a `mailto:` URI (without any query), and otherwise the address of `SECURITY_TXT_CONTACT_DEFAULT`, since an https contact would be a link outside the web app. It holds no IP address, user agent, or request host.

The notice goes out only when all of these hold:

- the save changes an email that was stored before (a new Account sends nothing);
- the old address had a verified `EmailAddress` row for the Account when the change was saved, compared lowercased. allauth's change of address saves the Account while the old row still exists, so the check reads it before `User.save()` deletes it. An address never shown to belong to the player is never mailed;
- the change is more than one of case (`Repro@example.org` to `repro@example.org` names the same mailbox);
- the Account is active, checked in the callback, which reads the stored row again;
- the login is not the old address again when the callback runs (a change undone in the same transaction sends nothing);
- neither the old nor the new address is a deletion's placeholder (`is_deleted_email`), so `delete_account` and the under-13 removal send nothing.

## Consequences

- A player whose login is taken over learns of it at the old address, and has a contact to act on.
- Raw writes (`QuerySet.update`, `bulk_update`, raw SQL, `loaddata`) skip `User.save()`, so they send no notice, as they already skip the old rows' delete.
- A stolen session could still change the email without the password, because `ACCOUNT_REAUTHENTICATION_REQUIRED` was off. ADR 0084 (#427) now requires a recent reauthentication before a change of address.
- Delivery is at least once, like every email through the outbox (ADR 0016).
- Account deletion keeps a pending notice to the old address. `delete_account` deletes the queued emails to the Account's addresses (its login and its `EmailAddress` rows), and the old address is neither once the change is saved. This is on purpose: deleting the row would let someone who took over the Account and then deleted it suppress the notice. The sweep removes the row within three days, and it names no address or other data.
