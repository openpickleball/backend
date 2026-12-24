# 0158. Passkeys in the admin

- Status: Proposed
- Date: 2026-12-23

This is the decision issue #466 asks for. Nothing in it is built. The build starts only after the project owner accepts it. It would amend [ADR 0045](0045-harden-the-admin.md) (a passkey opens the admin, and which passkey steps count there) and [ADR 0056](0056-passkeys.md) (one more origin, for staff only, and a password reset keeps a staff Account's passkeys). [ADR 0063](0063-api-hosts-routes-and-admin.md) stays: the admin answers on `api.openpb.org` only.

## Context

The project owner said yes on 2026-12-23 to staff signing in to the admin with a passkey. A passkey cannot be typed into a fake page, so it is stronger than a password and a code. What is open is where the passkey step happens.

How it works today (django-allauth 65.22.1):

- The admin opens for an active staff Account with a TOTP authenticator (`has_totp`), whose session took an MFA step within `ADMIN_SESSION_SECONDS` (one hour). A write needs a step within `ADMIN_REAUTHENTICATION_SECONDS` (five minutes). Both limits read `last_mfa_at`.
- The admin's login page takes a password, then a code. It has no passkey button. Staff whose only method is a passkey get a page asking them to set up an authenticator app, and staff or superuser status cannot be granted to them.
- A passkey is made for the relying party `openpb.org`. A browser lets any page on `openpb.org` or a subdomain ask for it. OPEN then accepts only the exact origins in `WEBAUTHN_ALLOWED_ORIGINS`, which in production is `https://app.openpb.org` alone. The admin is on `https://api.openpb.org`, so a passkey used there is refused.

Checking the code turned up three facts that matter once a passkey opens the admin:

1. **User verification is not always required.** User verification is the device's PIN, fingerprint, or face check. Signing in with a passkey alone requires it. Using one after a password, or to reauthenticate, only prefers it: a touch of a security key with no PIN is accepted, and `last_mfa_at` counts it.
2. **The origin of a passkey step is forgotten.** `last_mfa_at` counts any passkey step, wherever it was made. A script injected into the PWA could ask a staff member for a passkey, and the attacker could send the answer to `api.openpb.org` from their own browser. That opens the admin today for staff who have both TOTP and a passkey.
3. **A password reset by email removes every passkey, but keeps TOTP.** The recovery codes go too when no other method is left. Someone who controls the mailbox of a passkey-only staff Account can reset the password, sign in with it, and enroll a method of their own. The admin then opens. Today few staff Accounts could be in this state, since a grant needs TOTP. Allowing passkey-only staff would make it normal.

## Decision

### Where the passkey step happens

**On the admin's own login page, with an origin that only the admin's use accepts (option B below).**

- A new setting, `ADMIN_WEBAUTHN_ORIGIN`, holds one exact origin, checked like the other origin settings and by `accounts.W001`. Production sets `https://api.openpb.org`. It is empty by default. Empty means the admin works as it does today, with TOTP only, so clearing it turns the feature off without a release.
- `WEBAUTHN_ALLOWED_ORIGINS` does not change.
- A passkey from the admin's origin is accepted for passkey login, for the step after a password, and for reauthentication, and only when the Account is active staff. Anyone else gets `incorrect_code`, the answer for any bad passkey. It is never accepted for adding a passkey, which stays in the PWA.
- **The admin counts a passkey step only when it was made on the admin's origin and with user verification.** The passkey views note this in the session when they accept the step, and the admin's two time limits read the note. It is not in allauth's answers. TOTP and recovery code steps count as they do today. Adding a passkey, or using one in the PWA, does not open the admin.

### The rest

- **Who gets in.** With the setting on, the admin's rule, the set-up page, and the rule for granting staff or superuser status accept TOTP or a passkey. Recovery codes alone still never count as a method. The messages name both methods.
- **Login page.** It offers "Sign in with a passkey" (`auth/webauthn/login`), and after a password a passkey (`auth/webauthn/authenticate`) or a code. The second path matters: a passkey added without the passwordless option may not be found by the browser for passkey login, but works after a password. The script stays a static file, with no change to the Content Security Policy.
- **Writes.** The page offers a passkey (`auth/webauthn/reauthenticate`) or a code, whichever the Account has. A write without a recent step still runs nothing.
- **User verification.** The admin's script asks for it as required, and the server decides, by the rule above. Players' passkey steps do not change. Staff with a security key must set a PIN on it.
- **Password reset.** A reset by email keeps the passkeys of an Account with `is_staff` or `is_superuser`, as it keeps TOTP for everyone. The mailbox alone then never replaces a staff member's second factor. Every session still ends. Other Accounts keep ADR 0056's rule.
- **Audit.** Admin changes are recorded as before. A passkey login or reauthentication still records no event of its own.

## What an attacker gains, by option

In each row the attacker has no staff passkey or device.

| Option | What it opens |
| --- | --- |
| **A.** Add `https://api.openpb.org` to `WEBAUTHN_ALLOWED_ORIGINS` | A script injected into any page on `api.openpb.org` (the API docs, the admin) could ask **any player** for a passkey, and the attacker could sign in as that player. Today such a passkey is refused. Fact 2 also stays: a flaw in the PWA can still lead to the admin. |
| **B.** An admin-only origin, for staff only (proposed) | The same script could ask only **staff**. It could already ride a staff member's open admin session, or show a fake code form, so this adds little. Players gain no exposure, and a passkey step made in the PWA no longer opens the admin. |
| **C.** The step on `app.openpb.org`, then a hand-off to the admin | A flaw in the PWA leads straight to the admin, which ADR 0063 set out to prevent. Cookies are per host, so the step must be passed on in a one-time token, a new thing to steal or to plant on someone. |
| **D.** The admin on its own host, such as `admin.openpb.org` | The least: no other page shares its origin. The new host's origin must still be allowed, so it needs option B's rules too. |
| **E.** Change nothing | Nothing new. Staff stay on codes, which a fake page can collect. |

No option helps against malware on a staff member's device, or someone who can unlock their passkeys (the device and its PIN, or the cloud account that syncs them). Such a person needs no password: **one passkey alone opens the admin.** That is what the issue asks for, and it is the main thing to accept here. A staff member who keeps TOTP or recovery codes can also still be tricked out of a password and a code, so a passkey removes that risk only for steps taken with it.

## Losing a passkey, and lockout

| The staff member | What happens |
| --- | --- |
| Lost the passkey, has TOTP or another passkey | Signs in with that, and removes the lost one in the PWA. |
| Lost the passkey, has recovery codes and the password | Signs in to the admin with the password and a code, and adds a new passkey in the PWA. |
| Lost the passkey and the codes | Locked out of the Account. A password reset does not help, by design. This is already so for TOTP. |
| Reset the password by email | Keeps the passkey, and signs in with it. |

- For the third row, a person with production console access would remove the lost method after checking who is asking. No command or runbook covers that today. The build adds a runbook section, and that removal must be recorded as `mfa.change`.
- Staff are advised, not required, to have two passkeys on different devices, or a passkey and TOTP, and to save the recovery codes.
- OPEN has no rule that protects the last superuser: one can lose every method or be deactivated. This record adds none. Two superusers, each with a way back in, is the advice.
- When `SECRET_KEY` is rotated and the old key is dropped, older passkeys stop working for passkey login (ADR 0056). They still work after a password, so the admin's second path covers this. An Account with no password needs a reset first.

## Taking a passkey away

- The staff member removes it in the PWA, after an MFA reauthentication (ADR 0105). That ends the Account's other sessions, the admin's included. If it was the last method, the admin closes at the next request, since the rule reads the database each time.
- Staff cannot remove another Account's passkey in the admin. To stop someone at once, a superuser turns off `is_active`, or `is_staff` for the admin alone. Both take effect at the next request, and an inactive Account cannot sign in with a passkey.
- **The last-admin refusal does not change.** `last_mfa_admin` (ADR 0057) protects an Organizer's last admin with MFA and already counts passkeys. It does not protect the admin site: staff may remove their own last method and lose the admin until they add one.
- The rules for staff and superuser Accounts stay as in ADR 0045 and ADR 0048: only a superuser grants power, and no staff or superuser Account is deleted in the admin.

## Consequences

- Staff with TOTP keep working unchanged, with one exception in their favor: a reset no longer removes their passkeys.
- Issue #466 asks that a passkey from outside `WEBAUTHN_ALLOWED_ORIGINS` be refused on the admin's paths. Here the admin's own origin is the one exception. An origin in neither setting is refused, and one from the PWA does not open the admin.
- Someone who takes over a staff Account that has no method yet can add their own passkey, and a reset no longer removes it. The same is true of TOTP today (ADR 0045). The answer is the same: enroll a new superuser at once, and deactivate an Account that may be taken over.
- The session's note is one more thing the passkey views must get right. Tests must show that a passkey step from the PWA's origin, one without user verification, and an enrollment each leave the admin closed.
- An outage of the passkey path never locks out staff who also have TOTP or codes.
- Moderators who are not staff, and owners of production Partner Applications, also need MFA for the API. A reset still removes their passkeys, as ADR 0056 decided. Whether to keep them is a separate question.

## Alternatives considered

- **Option A, the shared allowed origins.** It is the smallest change: one production setting, plus the login page. Rejected because it opens every player's passkey to another host so that a few staff can use theirs.
- **Option C, the step in the PWA.** Rejected: it needs work in two repositories, and ties the admin's security to the PWA's.
- **Option D, a separate host.** The strongest separation, and it can come later by changing the setting's value with the domain and routes. Not proposed now: it changes ADR 0063 and needs DNS, a domain, and new ingress rules for a small staff.
- **Option E, TOTP only.** The owner chose passkeys.
- **Serving the admin on `app.openpb.org`.** ADR 0063 rejected it.
- **A passkey only as the second factor, always after a password.** It keeps two separate things to steal. Not proposed: the issue asks for a passkey alone, and a verified passkey is already a device plus a PIN or fingerprint. It is the fallback if one passkey is too little for the admin.
- **Requiring user verification everywhere** (`MFA_WEBAUTHN_USER_VERIFICATION`). It would break the second factor of players whose security key has no PIN.
- **A reset that removes staff passkeys and also takes away staff status.** It closes fact 3 too, but anyone with the mailbox could demote the last superuser.
- **Requiring two methods before a staff grant.** Safer against lockout, but it blocks the passkey-only staff the issue asks for.

## The owner's choice

1. Where the passkey step happens: option B as proposed, or A, C, D, or E.
2. Whether a password reset keeps a staff Account's passkeys, as proposed. If not, passkey-only staff should not be allowed.
