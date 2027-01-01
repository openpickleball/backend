# 0158. Passkeys in the admin

- Status: Accepted
- Date: 2026-12-23
- Amended by: [ADR 0182](0182-email-players-when-their-sign-in-methods-change.md) (a change of a staff member's two-factor methods now emails them)

This is the decision issue #466 asks for. The project owner accepted it on 2026-12-24, with option B below, and #466 built it the same day. `ADMIN_WEBAUTHN_ORIGIN` is empty by default. Until production sets it, the admin takes codes only, as the Context section describes. The user verification and password reset rules for staff apply without it. The runbook's section "A staff member lost their two-factor method" covers a lockout. It amends [ADR 0045](0045-harden-the-admin.md) (a passkey opens the admin and allows a staff grant), [ADR 0056](0056-passkeys.md) (one more origin, for staff only; a staff Account's passkey steps always need user verification; and a password reset keeps its passkeys), and [ADR 0105](0105-two-factor-reauthentication-before-adding-a-login-email.md) (what it says of that reset). [ADR 0063](0063-api-hosts-routes-and-admin.md) stays: the admin answers on `api.openpb.org` only.

## Context

The project owner said yes on 2026-12-23 to staff signing in to the admin with a passkey. A passkey cannot be typed into a fake page, so it is stronger than a password and a code. What was still open is where the passkey step happens.

How it works today (django-allauth 65.22.1):

- The admin opens for an active staff Account with a TOTP authenticator (`has_totp`), whose session took an MFA step within `ADMIN_SESSION_SECONDS` (one hour). A write needs a step within `ADMIN_REAUTHENTICATION_SECONDS` (five minutes). Both limits read `last_mfa_at`.
- The admin's login page takes a password, then a code. It has no passkey button. Staff whose only method is a passkey get a page asking them to set up an authenticator app, and staff or superuser status cannot be granted to them.
- A passkey is made for the relying party `openpb.org`. A browser lets any page on `openpb.org` or a subdomain ask for it. OPEN then accepts only the exact origins in `WEBAUTHN_ALLOWED_ORIGINS`, which in production is `https://app.openpb.org` alone. The admin is on `https://api.openpb.org`, so a passkey used there is refused.

Checking the code turned up three facts that matter once a passkey opens the admin:

1. **User verification is not always required.** User verification is the device's PIN, fingerprint, or face check. Signing in with a passkey alone requires it. Using one after a password or to reauthenticate, or adding one as a second factor, only prefers it: a touch of a security key with no PIN is accepted, and `last_mfa_at` counts it.
2. **A flaw in the PWA can already lead to the admin.** A script injected into the PWA could ask a staff member for a passkey, and the attacker could send the answer to `api.openpb.org` from their own browser. `last_mfa_at` counts any passkey step, wherever it was made, so one prompt opens the admin today for staff who have both TOTP and a passkey, if the attacker also knows its private path. ADR 0063 keeps the PWA's cookie away from the admin, but not this.
3. **A password reset by email removes every passkey, but keeps TOTP.** The recovery codes go too when no other method is left. Someone who controls the mailbox of a passkey-only staff Account can reset the password, sign in with it, and enroll a method of their own. The admin then opens. Today few staff Accounts could be in this state, since a grant needs TOTP. Allowing passkey-only staff would make it normal.

## Decision

### Where the passkey step happens

**On the admin's own login page, with an origin that only the admin's use accepts (option B below).**

- A new setting, `ADMIN_WEBAUTHN_ORIGIN`, holds one exact origin, checked like the other origin settings and by `accounts.W001`. Production sets `https://api.openpb.org`. It is empty by default. Empty means the admin takes TOTP only, as today, so clearing it turns passkeys in the admin off without a release.
- `WEBAUTHN_ALLOWED_ORIGINS` does not change.
- A passkey from the admin's origin is accepted for passkey login, for the step after a password, and for reauthentication, and only when the Account is active staff. Anyone else gets `incorrect_code`, the answer for any bad passkey. It is never accepted for adding a passkey, which stays in the PWA.
- The admin's two time limits keep reading `last_mfa_at`, unchanged (amended below). A passkey reauthentication already moves it.

### The rest

- **Who gets in.** With the setting on, the admin's rule, the set-up page, and the rule for granting staff or superuser status accept TOTP or a passkey (amended below). Recovery codes alone still never count as a method. The messages name both methods.
- **Login page.** It offers "Sign in with a passkey" (`auth/webauthn/login`), and after a password a passkey (`auth/webauthn/authenticate`) or a code (amended below). The second path matters: a passkey added without the passwordless option may not be found by the browser for passkey login, but works after a password. The script stays a static file, with no change to the Content Security Policy.
- **Writes.** The page offers a passkey (`auth/webauthn/reauthenticate`) or a code, whichever the Account has (amended below). A write without a recent step still runs nothing.
- **User verification.** For an Account with `is_staff` or `is_superuser`, every passkey step needs it, in the PWA too: passkey login as today, and also the step after a password, reauthentication, and adding a passkey, which counts as an MFA step too. The server asks for it as required and refuses an answer without it. A touch alone then does not open the admin or allow a write. The one remainder is a touch from before the Account became staff, or before the release: it counts until the time limits above pass. Players' passkey steps do not change. Staff whose security key has no PIN must set one, or use a code (amended below).
- **Password reset.** A reset by email keeps the passkeys of an Account with `is_staff` or `is_superuser`, as it keeps TOTP for everyone. The mailbox alone then never replaces a staff member's second factor. Every session still ends. Other Accounts keep ADR 0056's rule. This rule and the one above do not depend on the setting.
- **Audit.** Admin changes are recorded as before. A passkey login or reauthentication still records no event of its own.

## What an attacker gains, by option

In each row the attacker has no staff passkey or device.

| Option | What it opens |
| --- | --- |
| **A.** Add `https://api.openpb.org` to `WEBAUTHN_ALLOWED_ORIGINS` | A script injected into any page on `api.openpb.org` could ask **any player** for a passkey, and the attacker could sign in as that player. Today such a passkey is refused. Those pages are the admin, the API docs, and the rating card when opened by itself, which shows names players chose. |
| **B.** An admin-only origin, for staff only (chosen) | The same script could ask only **staff**, and one approved prompt gives the attacker their own admin session. Today it would have to use a session already open, or get a password and a code typed into a fake form, so this is a real new risk for staff. Players gain no exposure. |
| **C.** The step on `app.openpb.org`, then a hand-off to the admin | Nothing new on `api.openpb.org`'s pages. Cookies are per host, so the step must be passed on in a one-time token, a new thing to steal or to plant on someone. The admin then depends on the PWA by design. |
| **D.** The admin on its own host, such as `admin.openpb.org` | The least: a flaw in the docs or the rating card is no longer on the admin's origin. The new origin must still be allowed, so it needs option B's rules too. |
| **E.** Change nothing | Nothing new. Staff keep typing codes, which a fake page can collect. |

**Fact 2 stays under every option**, for every staff member with a passkey, and this feature means more of them will have one. The PWA is where an Account's methods are managed, so a flaw there that gets a staff member to approve prompts can also add a method of the attacker's own. Refusing PWA passkey steps in the admin would not close it (see the alternatives). The Content Security Policy, which allows no inline or outside script, is the main guard on Django's pages. The PWA has to guard its own.

No option helps against malware on a staff member's device, or someone who can unlock their passkeys (the device and its PIN, or the cloud account that syncs them). Such a person needs no password: **one passkey alone opens the admin.** That is what the issue asks for, and it is the main thing to accept here. A staff member who keeps TOTP or recovery codes can also still be tricked out of a password and a code, so a passkey removes that risk only for steps taken with it.

## Losing a passkey, and lockout

This table is for an admin that also takes codes. The amendment below says what changes when it takes only a passkey.

| The staff member | What happens |
| --- | --- |
| Lost the passkey, has TOTP or another passkey | Signs in with that, and removes the lost one in the PWA. |
| Lost the passkey, has recovery codes and the password | Signs in to the admin with the password and a code, and adds a new passkey in the PWA. |
| Lost the passkey and the codes | Locked out of the Account. A password reset does not help, by design. This is already so for TOTP. |
| Has only a security key with no PIN | Cannot use it for any step until they set a PIN on it. The grant rule cannot see this, so a grant can go through. The login page says what to do. |
| Has a passkey and no TOTP, and the setting is cleared | The admin closes to them until they add TOTP in the PWA. Before clearing it, make sure a superuser has TOTP. |
| Reset the password by email | Keeps the passkey, and signs in with it. |

- For the third row, a person with production console access would remove the lost method after checking who is asking. No command or runbook covers that today. The build adds a runbook section, and that removal must be recorded as `mfa.change`.
- Staff are advised, not required, to have two passkeys on different devices, or a passkey and TOTP (amended below), and to save the recovery codes.
- OPEN has no rule that protects the last superuser: one can lose every method or be deactivated. This record adds none. Two superusers, each with a way back in, is the advice.
- When `SECRET_KEY` is rotated and the old key is dropped, older passkeys stop working for passkey login (ADR 0056). They still work after a password, so the admin's second path covers this. An Account with no password needs a reset first.

## Taking a passkey away

- The staff member removes it in the PWA, after an MFA reauthentication (ADR 0105, amended below). That ends the Account's other sessions, the admin's included. If it was the last method, the admin closes at the next request, since the rule reads the database each time.
- Staff cannot remove another Account's passkey in the admin. To stop someone at once, a superuser turns off `is_active`, or `is_staff` for the admin alone. Both take effect at the next request, and an inactive Account cannot sign in with a passkey.
- **The last-admin refusal does not change.** `last_mfa_admin` (ADR 0057) protects an Organizer's last admin with MFA and already counts passkeys. It does not protect the admin site: staff may remove their own last method and lose the admin until they add one.
- The rules for staff and superuser Accounts stay as in ADR 0045 and ADR 0048: only a superuser grants power, and no staff or superuser Account is deleted in the admin.

## Consequences

- Staff with TOTP keep signing in to the admin as they do now. Two things change for those who also have a passkey: a reset no longer removes it, and it always needs user verification.
- Issue #466 asks that a passkey from outside `WEBAUTHN_ALLOWED_ORIGINS` be refused on the admin's paths. Here the admin's own origin, for staff, is the one exception. An origin in neither setting is refused everywhere.
- Someone who takes over a staff Account that has no method yet can add their own passkey, and a reset no longer removes it. The same is true of TOTP today (ADR 0045). The answer is the same: enroll a new superuser at once, and deactivate an Account that may be taken over.
- A passkey login on the admin's page makes an ordinary session on `api.openpb.org`, good for the API too, as a login with a code does today (ADR 0045).
- The build also updates the records that repeat ADR 0056's reset rule (ADR 0057 and ADR 0151), the Authentication rules, the README's admin section, the messages, and the tests that pin TOTP for staff, whose factory enrolls every staff Account in TOTP.
- If the passkey path breaks, staff with TOTP still get in with a code (amended below).
- Two related gaps stay open for people who are not staff. A reset still removes the passkeys of moderators and of owners of production Partner Applications, who also need MFA for the API. The Organizer step-up still accepts a touch with no PIN. Each is a separate question, and so is an email to staff when their MFA methods change, which would make an attack through fact 2 visible (added later by ADR 0182).

## Amendment of 2027-01-01: requiring a passkey (#979)

A passkey cannot be typed into a fake page. A password and a code can, and the admin still took them, so a phished password and code opened it, for staff with a passkey too. They could also add a passkey of the attacker's own.

**The decision.** A new setting, `ADMIN_REQUIRE_PASSKEY`, makes the admin take only a passkey. While it is on:

- **Who gets in.** Only a passkey is a method for the admin: for the admin's own rule, for the set-up page, and for granting `is_staff` or `is_superuser`. An existing grant is not checked again.
- **The time limits.** Both read the latest passkey step of the session (`last_admin_step_at`). A TOTP or recovery code neither extends nor replaces it. A code typed after a passkey step takes nothing away.
- **Passkey changes.** A staff or superuser Account that has a passkey can get creation options, add a passkey, or remove one only when its latest reauthentication was a passkey one (`needs_passkey_step`). The 401 offers only the passkey. Renaming one does not need it, because it changes no method.
- **The first passkey.** An Account with no passkey has no such step to take, so it adds the first one as before, also after the console removed a lost one.
- **The login page.** It offers no code, and says how to add a passkey. The password step stays, because a passkey stored without the passwordless option is found only after it.

Players and Organizer members see no change. The Organizer step-up still takes any second factor.

**Why a setting, and why it is off.** Issue #979 asked for no new setting: the rule would have followed `ADMIN_WEBAUTHN_ORIGIN`. Production already sets that, so the release itself would have locked out any staff member with no passkey. With its own setting, the release changes nothing, the maintainer checks with `manage.py check_staff_passkeys` first, and the way back is to change one variable. The setting needs `ADMIN_WEBAUTHN_ORIGIN`. Without it the admin would take nothing at all, so startup stops, the deploy fails, and the release before it keeps serving. The Security tab counts "Staff without a passkey" whatever the setting says. The runbook's section "Require a passkey for staff in the admin" has the steps.

**Losing a passkey, while it is on.** Another passkey opens the admin. TOTP and recovery codes no longer do, and they can neither add a passkey nor remove the lost one. With no passkey left to use, a person with console access removes the lost ones (`remove_lost_method`), and the staff member adds a new first one in the app. If the passkey path itself breaks, someone with hosting access turns the setting off. So two passkeys on different devices matter more than before. Hosting access can reset any staff Account, so it must be protected at least as well as the admin.

**What stays open:**

- A staff member with no passkey yet. A phished password and code can still add the first passkey, and then open the admin. That is why everyone adds theirs before the setting is turned on, and why a grant needs one. Adding a passkey counts as a passkey step for that session, as adding any method does, so a first passkey opens the admin at once, with no second step.
- A passkey that somebody planted with a phished password and code before the setting is on, or before the Account is staff. It stays trusted. The command shows how many passkeys each staff member has, and the runbook has each person check their own list, right before the setting is turned on and before somebody is made staff.
- TOTP and recovery codes of staff still change after a code. They no longer open the admin.
- The API still takes a code for staff, a moderator's operations included.
- Fact 2 above, malware on a staff member's device, and someone who can unlock their passkeys.
- Anyone with hosting access, who can turn the setting off or use the console.

**Other paths that change a method or staff status.** Each was checked and left as it is:

| Path | Why it is left |
| --- | --- |
| A password reset | It keeps the passkeys and codes of staff and superusers, and adds no method (`remove_passkeys_after_reset`). |
| Sign-in with Google or Facebook | It adds no authenticator. An Account with a method still has to use it. |
| `remove_lost_method` | It needs the production console. It adds nothing, and records its event. |
| `createsuperuser` and any other command or shell in the console | It needs the production console, which can change anything. The new superuser has no passkey, so the admin stays closed to it until it adds one. |
| The admin's form to add an Account | It grants nothing: staff status comes only from the change form, which checks. |
| Groups and permissions in the admin | Only a superuser changes them, and they do not open the admin without staff status. |
| Account deletion | It removes every method and clears staff status. It refuses staff and superusers. |
| allauth's own admin for authenticators | OPEN unregisters it, so staff can neither see nor change one there. |
| allauth's own pages and sign-up with a passkey | The pages are not served, and that sign-up is off. |

**Alternatives for the amendment.**

- *The rule follows `ADMIN_WEBAUTHN_ORIGIN`, with no new setting.* Rejected above: it locks people out on the day of a release.
- *Only refuse a code from staff who have a passkey.* Nobody is locked out, but a staff member without one stays open to phishing for good, and nobody can tell from the setting whether the admin is safe.
- *Need a passkey for the API too.* A larger change for moderators, and the app would have to ask for it. It is a separate question.

## Alternatives considered

- **Option A, the shared allowed origins.** It is the smallest change: one production setting, plus the login page. Rejected because it opens every player's passkey to another host so that a few staff can use theirs.
- **Option C, the step in the PWA.** Rejected: it needs work in two repositories, and ties the admin's security to the PWA's.
- **Option D, a separate host.** The strongest separation. It can come later, by changing the setting's value along with the domain and routes, and the passkeys keep working. Not chosen now: it changes ADR 0063 and needs DNS, a domain, and new ingress rules for a small staff.
- **Option E, TOTP only.** The owner chose passkeys.
- **Serving the admin on `app.openpb.org`.** ADR 0063 rejected it.
- **Counting a passkey step only when it was made on the admin's page.** It would stop the one-prompt form of fact 2. Rejected because it does not hold: with a second prompt, the same attacker can use the PWA's passkey steps to add an authenticator app or make new recovery codes, and those steps count. Closing fact 2 means changing where staff manage their methods, which is a larger decision. Each such change is recorded in the audit log. When this was decided, OPEN emailed nobody about it (ADR 0043), and the staff member might get only the email about a new sign-in (ADR 0047). Since ADR 0182, OPEN emails them about each change.
- **A passkey only as the second factor, always after a password.** It keeps two separate things to steal. Not chosen: the issue asks for a passkey alone, and a verified passkey is already a device plus a PIN or fingerprint. It is the fallback if one passkey is too little for the admin.
- **Requiring user verification everywhere** (`MFA_WEBAUTHN_USER_VERIFICATION`). It would stop players whose security key has no PIN from using it as a second factor.
- **A reset that removes staff passkeys and also takes away staff status.** It closes fact 3 too, but anyone with the mailbox could demote the last superuser.
- **Requiring two methods before a staff grant.** Safer against lockout, but it blocks the passkey-only staff the issue asks for.

## The owner's decision

The project owner decided both questions on 2026-12-24 (recorded on #466):

1. The passkey step happens where option B puts it: the admin's origin is accepted for staff only, through a new setting. This accepts that one approved prompt opens the admin.
2. A password reset keeps a staff Account's passkeys.
