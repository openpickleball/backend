# 0105. A two-factor reauthentication before an Account with MFA adds a login email

- Status: Proposed
- Date: 2026-12-05

This answers issue #464. It amends ADR 0084 and ADR 0043.

## Context

An Account's email is its login. A player changes it through allauth's headless `account/email`: adding an address starts the change, and the new address becomes the login once it is verified (ADR 0081, ADR 0084).

An Account with two-factor on (TOTP or a passkey) could not add an address at all. allauth refuses it with `add_email_blocked` whenever email verification is by link and `MFA_ALLOW_UNVERIFIED_EMAIL` is off, which is OPEN's setup. ADR 0043 told the player to remove TOTP, change the address, and set TOTP up again. Organizer members and staff must keep two-factor on, so in practice they could never change their login email, and turning two-factor off to do it weakens the Account at the moment it is most exposed.

`MFA_ALLOW_UNVERIFIED_EMAIL` stays off for its own reason: it also stops an Account with an unverified address from turning two-factor on. Verification by code stays off (ADR 0043, the Authentication rules).

## Decision

The maintainer made these decisions on #464.

1. **allauth's refusal is lifted only after a recent two-factor reauthentication.** For an Account with MFA, adding an address is allowed when the session's latest reauthentication, within `ACCOUNT_REAUTHENTICATION_TIMEOUT`, was a two-factor one: `auth/2fa/reauthenticate` with a TOTP code or a recovery code, or `auth/webauthn/reauthenticate` with a passkey (allauth records each as method `mfa`). A password reauthentication is not enough, and neither is a password reauthentication made after a code: the latest one decides. A login alone never counts (ADR 0084). This reuses ADR 0084's reauthentication; there is no new mechanism.
2. **The lift is narrow.** OPEN's receiver `apps.accounts.receivers.lift_add_email_block` takes the place of allauth's `allauth.mfa.signals.on_add_email` on allauth's `_add_email` signal (`AccountsConfig.ready`). It calls allauth's receiver first, so every rule there still applies, and handles only its `add_email_blocked` refusal, only inside a request whose signed-in Account is the one adding the address. `apps.accounts.mfa.reauthenticated_with_mfa` reads the session's records the way allauth's own reauthentication check does. Anywhere else (no request, or another Account) the refusal stands. allauth's reauthentication check after the input (ADR 0084) still runs. If the disconnect ever finds nothing, allauth's receiver runs first and the refusal stands.
3. **The answer is allauth's 401.** Without that step, an Account with MFA gets allauth's reauthentication 401 (`meta.is_authenticated` true, the flows in `data.flows`, `mfa_reauthenticate` among them), not the 400 `add_email_blocked`. The client does the two-factor step and sends the request again. Nothing is added or mailed before that. There is no new flag on the session or the email list. OPEN's allauth OpenAPI document describes this 401 on adding an address.
4. **Everything else stays as ADR 0081 and ADR 0084 have it.** The old address stays the login until the new one is verified, and the old address gets the change notice. Marking an address as primary and removing one still need a recent reauthentication of any kind, as before.

## Consequences

- A player with two-factor on changes their login email without turning two-factor off.
- A stolen session of an Account with MFA cannot start a change of login address with one password reauthentication: the add needs a two-factor reauthentication. This is only as strong as the MFA management views, which still accept a password reauthentication (ADR 0043, ADR 0056): a session that passed MFA and knows the password can make new recovery codes or add a passkey, then reauthenticate with it. This decision does not change those views.
- Marking a verified address as primary still needs only a reauthentication of any kind (ADR 0084), as the maintainer decided. With `ACCOUNT_CHANGE_EMAIL` an Account rarely holds a second verified address, since `User.save()` deletes the other rows once a change is confirmed.
- The 401 lists every flow the Account has, `reauthenticate` (the password) included. A client that reauthenticates with the password gets the same 401 again, so it should offer the two-factor step for an Account with MFA. The OpenAPI document says so.
- On `account/email`, allauth still checks the input first, so a duplicate or invalid address gets its 400 before the 401.
- The lift depends on allauth's private `_add_email` signal and its `add_email_blocked` code. An allauth upgrade that changes either is caught by the tests: the refusal would come back (the safe direction), and the tests that add an address would fail.

## Alternatives considered

- **Turn `MFA_ALLOW_UNVERIFIED_EMAIL` on, or switch to verification by code.** Rejected: both widen more than this case (turning on two-factor with an unverified address, the change-email input during signup).
- **Accept any recent reauthentication, the password included.** Rejected by the maintainer: the password alone would let a stolen session plus a leaked password move the login of an Account that has a second factor.
- **A flag on the session or the email list saying a two-factor step is needed.** Rejected by the maintainer: the 401 already names the flows.
- **Override allauth's `ManageEmailView` for both clients.** Rejected: more OPEN code over an allauth view (ADR 0084 rejected it too), when the signal is where allauth applies the refusal.
