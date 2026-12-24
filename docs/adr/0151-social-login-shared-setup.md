# 0151. Social login: the shared setup

- Status: Proposed
- Date: 2026-12-20
- Amends: [ADR 0014](0014-headless-account-authentication.md) (social login is installed, on the browser client only; login is still by email, by a passkey, or by a provider account already connected, never by an address a provider sends)
- Amends: [ADR 0084](0084-reauthentication-before-changing-the-login-email.md) (an Account with no usable password and no MFA can now sign in, through a provider; it reauthenticates only after it sets a password by reset)
- Amended by: issue #768, 2026-12-23 (a first password set by reset keeps the provider account the player is signed in with; before, a reset disconnected every one)
- Amended by: issue #177, 2026-12-23 (Google is the first provider, off by default; a provider turned off again leaves its connected accounts listed and disconnectable; provider callbacks are limited per client IP; see "Google (#177)")

This answers issue #176. The maintainer's decisions are on the issue (1a, 2a, 3a, 4a).

## Context

Players want to sign in to the PWA with an account they already have at a large provider, such as Google. A provider login is identity linking, a security-sensitive area (hard rule 8): a mistake here lets one person sign in as another. It is also a new source of personal data.

This record covers the setup every provider shares. Each provider gets its own issue, which turns it on in settings and adds its credentials. Until a provider's settings turn it on, it is not installed and nothing changes for players.

## Decision

django-allauth's `allauth.socialaccount` is installed. A provider's app is installed only when its settings turn it on, and every provider is off by default; a test checks that. The tests install allauth's `dummy` provider, which stands in for a real one, and Google's app with no credentials.

What a provider login may do:

- A provider login signs in only to the Account its provider account is already connected to. It never signs in to an Account by its address, whether or not the provider verified it (`SOCIALACCOUNT_EMAIL_AUTHENTICATION` off, auto connect off). OPEN's adapter also answers no to allauth's per-provider and per-app email sign-in settings (`can_authenticate_by_email`, `authenticate_by_email`), since allauth's lookup matches `EmailAddress` rows, not `get_by_natural_key`. A provider issue that wants it must replace both with OPEN's lookup and record why in an ADR.
- It never creates an Account by itself (`SOCIALACCOUNT_AUTO_SIGNUP` off). A new player finishes OPEN's provider signup: the age screen, the signup details, and both agreements, as at email signup. The rate limit, the 409 and 403 answers, the under-13 refusal and its session flag, and the signup hold are the same. A taken address gets email signup's answer (the owner is mailed, nothing is written), never allauth's `email_taken`, which names the provider. A provider account (provider and uid) that another Account holds by the time the signup is sent gets allauth's 400 `connected_other` with fixed text: nothing is written and the pending signup ends.
- A new Account has one address, its login. It is verified only when it equals, after normalization, an address the provider marked verified. Then the Player is made from the signup hold in the signup's transaction, with no verification mail. Any other address is verified by email first, as at email signup.
- No Player field comes from the provider's profile. allauth's copy of the provider's names onto the user is dropped.
- An Account with MFA still passes the MFA stage after a provider login. Staff, moderators, and application owners may use a provider (decision 2); the admin still needs a TOTP step.

Connecting and disconnecting:

- Both need a recent reauthentication (`SOCIALACCOUNT_REAUTHENTICATION_REQUIRED`). A signed-in connect without one goes back to the web app with allauth's `reauthentication_required` error before the provider round trip, and a signed-out one with `permission_denied`; allauth checks again at the callback. A login alone, by password or by provider, is not a reauthentication.
- An Account with no usable password and no MFA has no way to reauthenticate (decision 1). It connects, disconnects, changes its address, sets a first password, adds MFA, and deletes itself only after it sets a password through an emailed reset. `has_usable_password` stays in the user payload, so the app can tell the player.
- allauth refuses to disconnect the last way to sign in. A provider account another Account holds is refused with allauth's `connected_other`.
- A connect locks the Account row first. Under the lock it refuses an Account no longer active, a session whose row is gone, and a session whose auth hash no longer matches the Account (compared as Django's `get_user` does, fallback keys included), so it never lands on an Account a deletion just cleared or after a reset ended the session. A refused connect connects nothing. What a session row deleted during the callback answers is under the overtaken callback below.
- Lock order: Account, then session row, then provider account row. A callback from a signed-in session locks its Account first, inside the callback's transaction and before allauth saves the session (the login's state is used), so it takes the order a password change, a reset, and a deletion take. Without that, a connect waiting for the provider's token and a password change on another device could deadlock, and one answered 500 (#177). The session list follows the same order: ending sessions from it locks the Account before it deletes their rows, because the Audit Event's foreign key would otherwise lock the Account only at commit, after them. A signed-out callback locks no Account before the session: its session belongs to none. Every save of an existing provider account (allauth updates the row on each login) locks the Account row, then the provider account row, inside the callback's transaction, and refuses with `permission_denied` when the row was deleted or moved meanwhile. Deletion, reset, and disconnect take the same order, so a login can neither bring back a row they deleted nor deadlock with them. Disconnecting ends no session.

A password reset from a key disconnects the Account's provider accounts, in the reset's transaction, one `social.disconnect` event each (decision 3). Someone who knew the password could connect their own provider account, which then signs in alone, as a planted passkey would (ADR 0056).

It keeps one provider account, with no event, only when all of these hold (#768):

- The Account had no usable password before the reset.
- The request comes from a browser session signed in to that same Account. The app client never counts.
- That session signed in through that provider account, by allauth's own record in the session, and it is still connected. The session's last sign-in decides, second factors aside: a provider login abandoned at the second factor, then a passkey sign-in, keeps nothing.

The player has then shown control of both the mailbox and the provider account. In every other case all provider accounts are disconnected. Either way every other provider account and every passkey goes, and every session ends.

Having had no password is not enough. Someone can sign up with their own provider account and another person's address. If the mailbox owner opens the verification link, that provider account signs in to the Account. The owner's reset comes from a browser that never signed in through it, so it is disconnected and the person is locked out.

The reset locks the Account row first, then checks the emailed key again and reads the session, the password, and the records under the lock, before allauth sets the password. A key that no longer holds under the lock (it was used, or the password, an address, or the last login changed since allauth's first check) gets the ordinary invalid key answer, and nothing is written. So one key resets once, and a form sent twice cannot disconnect the provider account the first send kept.

What OPEN keeps:

- `SocialAccount.extra_data` is always `{}`, at signup, at connect, and on every later login (decision 4). A `pre_save` receiver clears it on every save, since allauth writes it before any adapter hook. The pending signup in the session holds none either. Tokens are never stored: no `SocialToken` row (`SOCIALACCOUNT_STORE_TOKENS` off), and the adapter drops the provider's access and refresh token from the login before allauth can hold it in the session.
- The provider's uid for the player is kept, with the provider id and the connect time. The data export lists them (`connected_providers`), and Account deletion deletes the rows on both paths.
- Each signup, connect, and disconnect records one `social.signup`, `social.connect`, or `social.disconnect` event, with the provider id only, never the uid or an address.
- `SocialAccount.__str__` returns the provider id only. allauth's SocialAccount, SocialApp, and SocialToken admins are unregistered.

Where it is served:

- Social login is on the browser client only. On the app client, `auth/provider/redirect`, `auth/provider/signup`, and `account/providers` answer 404. The provider token endpoint (`auth/provider/token`) answers 404 on both clients, and OPEN's allauth OpenAPI document leaves it out.
- The provider callbacks are under `/_allauth/accounts/<provider>/login/callback/`, with no `login/` page. The ingress routes `/_allauth/` on the web app's origin to the API (ADR 0063), so the callback keeps the browser's session cookie.
- The callback URL a provider is sent is built on `FRONTEND_URL`'s origin, never the request's Host header. OPEN wraps `OAuth2Adapter.get_callback_url` and `OpenIDConnectOAuth2Adapter.get_callback_url` for this, which Google and Facebook use. Some providers build the URL elsewhere (OAuth 1 providers, and a few OAuth 2 ones), so each provider issue checks its provider. Changing `FRONTEND_URL` changes the callback URL of every provider pinned to it. The redirect form's `callback_url` must be a path on the same origin or a URL on `FRONTEND_URL`'s exact origin. A failed login goes back to the form's `callback_url` with `?error=`; one whose state is lost (unknown or expired) goes to `{FRONTEND_URL}/account/provider/callback`, which is also OPEN's fallback after a connect (`get_connect_redirect_url`).
- Provider settings come from the environment through one helper (`_social_provider()` in `config/settings.py`): a provider is on only with its flag and both credentials, and settings refuse a half-set provider.
- allauth calls each provider's fixed token and profile endpoints with its own HTTP session, not `apps/outbound_http`. Those hosts are fixed in allauth's provider code, never taken from input, so the SSRF rules of ADR 0065 do not apply.
- Provider callbacks are limited to 30 a minute per client IP (`provider_callback` in `ACCOUNT_RATE_LIMITS`, the login limit's rate, #177), since each can make OPEN wait up to 5 seconds for the provider's token endpoint. The limit is checked before the callback's transaction opens. Over it, nothing is sent to the provider, nobody is signed in, the state stays unused, and the browser goes to `{FRONTEND_URL}/account/provider/callback?error=rate_limited`. The redirect form has no limit: concurrent callbacks can share one state, so a limit there would leak.
- A callback that another request of the same browser overtook, such as a reload while the provider is asked for a token, rolls back and goes to the same page with `error=unknown`, leaving the session cookie as it is, since the sign-in that won may just have set it (#177). This covers only a session row that is gone before the callback saves the state it used. That save locks the row until the callback commits, so a later delete, such as a sign-out in another tab while the provider is asked, takes effect after the commit. If it does so before Django's session middleware saves the session, the browser gets Django's 400 instead of the redirect. What the callback committed stands, a connect included.

### Google (#177)

Google is the first provider. It is off by default: `GOOGLE_LOGIN_ENABLED`, `GOOGLE_CLIENT_ID`, and `GOOGLE_SECRET` turn it on together. `docs/social-login.md` has the console steps and how to turn it on and off.

A Google login never signs in to an existing Account by its address, whether or not Google verified the address. The player signs in first and connects Google in settings. The reasons:

- Google says the address of a Google account can change and is not an identifier. The account id (`sub`) is, and it is the uid OPEN stores.
- `email_verified` says the address was verified. It does not say that its owner today is the owner of the OPEN Account.
- Linking by address would let whoever controls a Google account for that address skip the Account's password.

OPEN asks for the scopes `openid` and `email` only, never `profile`, since it uses no name or picture. It uses PKCE and online access, so Google sends no refresh token. Parameters added to OPEN's redirect endpoint change none of these. The callback URL is built on `FRONTEND_URL`, as the shared rule says.

A provider can be turned off again while players use it:

- A connected provider account stays. The player still sees it in the list, with the provider's name and no flows, and can disconnect it under the same rules: the reauthentication, the lock, the event, and the refusal to remove the last way to sign in.
- A pending signup from the provider no longer counts. The session gets ordinary answers, and `auth/provider/signup` answers 409.
- Signing in with the provider stops. Players use their password or passkey, or set a password by reset.

A changed client id ends only the pending signups from the old one, with the same answers. Connected accounts keep their flows and still sign in.

## Consequences

- Each provider issue only turns its provider on, documents its variables, and adds a test of its own settings. The rules above apply to it unchanged.
- A provider login counts as an authentication for the Organizer step-up of an Account without MFA (ADR 0057), as a password login does.
- A provider-verified address that is already some Account's login gets the verification answer, while a new one is signed in at once. Only someone who holds a provider account verified for that mailbox can see the difference.
- A refused connect of a provider account another Account holds still updates that row's `last_login`, allauth's own write before OPEN's checks. It holds no personal data.
- A player who signs up with a provider has no password. They sign in only through that provider until they set one by reset. A reset in the browser where they are signed in through it keeps it (#768). The emailed link often opens somewhere else: from an installed app on an iPhone it usually opens in Safari, which has its own session. Then the provider is disconnected, and they connect it again after signing in with the new password. Signing in with the provider in that other browser first does not help with the same email: any login changes the last login, so the key stops working, and they need a new one.
- The keep rule trusts the browser session. If someone else signed in to the Account with their own provider account in the player's own browser, and the player sets a first password from that same session, that provider account is kept. The player can see and disconnect it in their list of connected providers.
- allauth still lists `provider_token` among the flows it advertises for a provider that supports it. The endpoint answers 404, so an app that tries it gets nothing. With Google on, the app client's `config` also lists Google, with its client id, though the app client serves no social login (404). A later change can remove both.
- A callback waits for the provider inside its database transaction, for up to 5 seconds. It holds the player's session row and, for a signed-in player, the Account row meanwhile, so other changes to that Account wait, and rare clashes between requests are possible. Asking the provider before the transaction starts would remove this. It would change how allauth's callback runs and what is undone when it fails. Settle this before Google is turned on in production (`docs/social-login.md`).
- Social login on the app client (a native app) needs its own record: the token endpoint, and how a native app's callback works.
