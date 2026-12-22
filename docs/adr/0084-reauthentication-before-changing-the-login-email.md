# 0084. A recent reauthentication before changing the login email

- Status: Accepted
- Amended by: [ADR 0105](0105-two-factor-reauthentication-before-adding-a-login-email.md) (#464: an Account with MFA can add an address when its latest reauthentication within the timeout was a two-factor one; a password reauthentication alone gets the 401; MFA changes of an Account with MFA also need a two-factor reauthentication)
- Amended by: [ADR 0151](0151-social-login-shared-setup.md) (#176: a provider signup makes an Account with no usable password and no MFA; it reauthenticates only after it sets a password by reset)
- Date: 2026-11-30

This answers issue #427.

## Context

An Account's email is its login. Until now, any signed-in session could start a change of login address through allauth's headless `account/email` (add an address; with `ACCOUNT_CHANGE_EMAIL` the new address replaces the login once verified). Someone holding a stolen session, or a device left signed in, could move the login to their own mailbox without knowing the password. A password reset then goes to the new address, so the player cannot get the Account back on their own. ADR 0081 tells the old address after the change; it does not stop it.

allauth has one switch for this, `ACCOUNT_REAUTHENTICATION_REQUIRED` (default False). It gates every account action allauth treats as sensitive, not only the email change. With OPEN's installed apps (headless only, no social login, no phone numbers) and allauth 65.22, those actions are:

- `account/email`: adding an address (POST), marking one as primary (PATCH), and removing one (DELETE), which also cancels a pending change of address;
- `account/password/change` on its set path only, for an Account with no usable password. Login by code is off and a deleted Account cannot sign in, so a signed-in Account without a usable password signed in with a passkey: it has MFA and can reauthenticate with it;
- a phone change (OPEN stores no phone number) and connecting a social account (not installed; allauth's social setting defaults to this one).

MFA changes already need a reauthentication through their own setting, `MFA_REAUTHENTICATION_REQUIRED` (ADR 0043), which this does not change. An Account with MFA cannot add an address at all (allauth's `add_email_blocked`).

## Decision

1. **Turn on `ACCOUNT_REAUTHENTICATION_REQUIRED` as a whole**, rather than only for adding an address. It is allauth's own switch, so both headless clients and every email action (add, mark as primary, remove) are covered without overriding `ManageEmailView`, and an action allauth marks sensitive later is covered too. The extra gates (removing an address, setting a first password) only ask a signed-in player for their password, a code, or a passkey again.
2. **Keep allauth's time limit**, `ACCOUNT_REAUTHENTICATION_TIMEOUT` (300 seconds, its default, not set in settings), the same limit MFA changes and account deletion (#116) use. A login alone does not count: only allauth's reauthentication flows (`ACCOUNT_REAUTHENTICATION_METHODS`) do: `auth/reauthenticate` with the password, `auth/2fa/reauthenticate` with a code, or `auth/webauthn/reauthenticate` with a passkey. Confirming the new address (`auth/email/verify` with the emailed key) is not gated: it needs no session, and the address could only be added after a reauthentication.
3. **The answer is allauth's.** A gated request without a recent reauthentication gets allauth's 401 reauthentication response, with `meta.is_authenticated` true and the flows the Account can use in `data.flows` (`reauthenticate` for the password, `mfa_reauthenticate` for a code or a passkey, with its `types`). OPEN adds no error code of its own. The client reauthenticates and sends the request again. Nothing is added, changed, removed, or mailed before that.
4. **The admin needs nothing new.** A staff change of an Account's email in the admin already needs an MFA step within `ADMIN_REAUTHENTICATION_SECONDS` for every write (ADR 0045), and still sends ADR 0081's notice.

## Consequences

- A stolen session can no longer start a change of login address without the password, a code, or a passkey.
- A change of address added before this decision shipped stays pending: its holder can still resend the verification email (`PUT account/email`, which allauth does not gate) and confirm it, without a reauthentication. The player can remove it, after a reauthentication. The project owner accepted this risk on 2026-12-01 (comment on issue #427): no cleanup of pending changes and no gate on the resend, since the app has no email change screen yet, so few or no changes are pending, and the old address still gets the change notice (ADR 0081).
- Changing the email takes one more step: a client that gets this 401 (signed in, `meta.is_authenticated` true) must ask for the password, a code, or a passkey (the flows it lists) and send the request again, not treat it as signed out. Cancelling a pending change asks too.
- On `account/email`, allauth validates the input before it checks the reauthentication, so an invalid or refused address still gets allauth's 400 first, without a reauthentication. With `ACCOUNT_PREVENT_ENUMERATION` on, that 400 never says another Account has the address.
- An Account with no usable password and no MFA would get a 401 it cannot clear, with no flow, on every gated action (allauth offers it no reauthentication flow). No such Account could sign in when this was decided; since ADR 0151 a provider signup makes one, and it sets a password by reset first.
- For an Account with MFA, a password reauthentication is enough for marking an address as primary or removing one, unlike OPEN's MFA management views. It cannot add an address at all, and only a verified address can become primary.

## Alternatives considered

- **Gate only adding an address**, by overriding allauth's `ManageEmailView` for both clients. Rejected: more OPEN code over an allauth view, and marking as primary and removing would stay ungated unless each was overridden too.
- **A shorter or longer time limit of OPEN's own.** Rejected: no reason found to differ from the limit MFA changes and account deletion already use.
- **OPEN's own 403 `reauthentication_required`**, as the `/api/v1/` operations use. Rejected: these are allauth's endpoints, and allauth already answers MFA changes with its 401, so the client handles one shape for both.
