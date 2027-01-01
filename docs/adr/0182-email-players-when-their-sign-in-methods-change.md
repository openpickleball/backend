# 0182. Email players when their password or sign-in methods change

- Status: Accepted
- Date: 2027-01-01
- Amends: [ADR 0081](0081-tell-the-old-address-when-the-login-email-changes.md), decision 1 (OPEN sent only the email change notice), and [ADR 0043](0043-mfa-totp-and-recovery-codes.md) (a change of two-factor method sent no email), [ADR 0047](0047-account-security-limits-and-sessions.md) (a password change was limited by the minute only), and [ADR 0158](0158-passkeys-in-the-admin.md) (a change of a staff member's two-factor methods emailed nobody)

This answers issue #976.

## Context

A player hears by email when a new device signs in (ADR 0047) and when the login email changes (ADR 0081). Nothing told them when their password was changed or reset, when a two-factor method was added or removed, or when a Google or Facebook account was connected. Someone who took over an Account could do all of these without the player hearing of it.

allauth can send its own notices for most of these events. They are off (`ACCOUNT_EMAIL_NOTIFICATIONS`), because they hold the IP address and the user agent, and because allauth would send a second email for each change of login address (ADR 0081).

Issue #944 will end an AI assistant's access on some of the same events, so the events must be usable by more than an email.

## Decision

1. **`ACCOUNT_EMAIL_NOTIFICATIONS` stays off, and OPEN sends one notice of its own.** The template is `accounts/email/sign_in_changed`, sent through `queue_email()` to the Account's login address. OPEN does not override allauth's `send_notification_mail`. allauth calls it with a template name, not an event, and never calls it for what OPEN's own code changes: the removals a password reset makes, the admin's password pages, and the console.
2. **One OPEN signal carries every event.** `sign_in_method_changed` (`apps/accounts/sign_in_methods.py`) is sent inside the change's transaction, while the Account is locked. It holds the Account's id, what changed (`SignInMethodChange`), the provider's id for a provider account, and whether staff made the change. A receiver that raises makes the change fail with it. That is right for one that must end access, and the email's own receiver only registers a callback.
3. **allauth's signals feed it where they come at the right moment.** These are sent in the change's transaction: `password_changed`, `password_set`, `password_reset`, `authenticator_added` for a passkey, `authenticator_removed`, `social_account_added`, and `social_account_removed`. OPEN's own code reports the rest:
   - An authenticator app added, and new recovery codes: allauth sends its signals for these after the commit. A receiver could then no longer act together with the change.
   - The provider accounts and passkeys that a password reset removes: OPEN removes them itself, and allauth sends no signal.
   - Passwords set in the admin, and a method removed from the console: allauth takes no part.
4. **One action sends one email.** A reset that also removes passkeys and provider accounts sends one email that names all of them. So does one request that removes several passkeys. The recovery codes made with a first method, or removed with the last one, are part of that change and get no line of their own.
5. **The email says what changed and when, and nothing else.** It gives the time in UTC to the minute, that nothing is needed if the player made the change, and OPEN's security contact as plain text. It has no link, and no IP address, user agent, address, secret, code, or passkey name. It names the provider (such as Google), never the provider account.
6. **Staff changes are covered.** When staff set a new password for another Account or turn its password off, or a method is removed from the console (`remove_lost_method`), the player gets the notice, which says that OPEN staff did it. Staff who change their own password get the same notice as a player.
7. **Most of these changes have an hourly limit, which another session cannot use up for the player's repairs.** Each change now sends an email, and the provider's plan limits how many OPEN can send in a day. The limits are in `ACCOUNT_RATE_LIMITS`, and a request over one changes nothing and answers 429:
   - An Account can add authenticator apps and passkeys and make new recovery codes 20 times an hour, together (`add_sign_in_method`).
   - One session can make 20 changes an hour to authenticator apps, passkeys, recovery codes, and provider disconnects, removals included (`change_sign_in_method`). A removal counts only in its own session. If it counted for the Account, someone signed in elsewhere could use up the limit and stop the player removing a method they planted. Someone who copied the player's own session shares its count, and the player signs in again to get a new one.
   - An Account can change its password in the app 20 times an hour (`password_changed`), beside the 5 requests a minute it had. Only an accepted change counts, so wrong passwords do not use it up.

   Connecting a provider account and a password reset keep the limits they had. The admin's password pages have no limit: only staff with a recent two-factor step can use them.
8. **There is no setting to turn these emails off, and no in-app copy.** Someone with a stolen session could turn one off or dismiss the other (ADR 0075).

The notice is queued on commit, so a change that is rolled back sends nothing. A failure to queue it is logged with the error class only and never fails the change. An inactive Account gets none. Nor does a login address the Account has not verified, such as one staff just typed, because an address never shown to belong to the player is never mailed (ADR 0081). A reset is the exception: its key was mailed to that address.

## Consequences

- A player whose Account is taken over hears of each step and has a contact to act on.
- A change of login address still sends one email, to the old address (ADR 0081). After it, these notices go to the new address, so the email to the old address stays the one that matters then.
- Sign-up sends none of these: a password or a provider account that comes with a new Account is not a change.
- `manage.py changepassword` sends nothing. Only someone with the production console can run it, and Django's command has no hook. Staff use the admin's page.
- Deleting the Account deletes a notice that still waits to be sent, as it does every email to the Account's addresses (ADR 0048). ADR 0081 keeps its own notice because that one goes to an earlier address, which may be the only one the real player still reads. This one goes to the current login address, so someone who deletes the Account within moments of a change can stop a notice that has not gone out yet.
- Delivery is at least once, like every email through the outbox (ADR 0016).
- A new way to change how an Account signs in must report its change, or the player is not told. `.claude/rules/authentication.md` says so.
