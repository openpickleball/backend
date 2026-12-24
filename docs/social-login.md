# Social login

Players can sign in to the PWA with a provider account they already have. Google is the only provider so far (#177). This page tells a maintainer how to set it up, turn it on, and turn it off. The rules a provider login follows are in [ADR 0151](adr/0151-social-login-shared-setup.md).

Google is off by default, in every environment. Turn it on in production only after both of these:

- The published Privacy Policy names Google (openpickleball/frontend#766).
- The PWA release with the Google button is out.

## Settings

| Variable | Value |
| --- | --- |
| `GOOGLE_LOGIN_ENABLED` | `true` turns Google on. Empty or `false` leaves it off. |
| `GOOGLE_CLIENT_ID` | The client's id from the Google console. |
| `GOOGLE_SECRET` | The client's secret. Never commit it. |

Settings refuse to start when only one credential is set, or when the flag is on without both. The error names the variables, never a value. With both credentials set and the flag off, Google stays off.

## What OPEN asks Google for

- The scopes `openid` and `email` only. OPEN receives the Google account's id (`sub`), its address, and whether Google verified the address. It never asks for the profile, so it gets no name and no picture.
- Online access, so Google sends no refresh token. OPEN keeps no Google token.
- PKCE, which ties the sign-in to the browser that started it.

These are fixed in `config/settings.py` (`GOOGLE_PROVIDER_OPTIONS`).

## Email addresses

OPEN never signs in to an existing Account by a Google address, verified or not. Only a Google account the player connected, or signed up with, signs in. A player who already has an Account signs in first, then connects Google in settings.

The reasons:

- Google says the address of a Google account can change and is not an identifier. The `sub` value is.
- `email_verified` says the address was verified. It does not say that its owner today is the owner of the OPEN Account.
- Linking by address would let whoever controls a Google account for that address skip the Account's password.

A new player's address needs no email from OPEN when Google verified it and the player keeps it in the signup form. Any other address is verified by email first.

## Set up the Google client

Do this once, near the time Google is turned on. Google deletes a client that goes unused for six months, after an email 30 days before. The console is the [Google Auth Platform](https://console.cloud.google.com/auth).

1. Project: create it from a Google account an OPEN maintainer controls for the project.
2. Branding: set the app name `OPEN`, the support email, the home page `https://openpb.org`, the privacy policy and terms links as published there, the authorized domain `openpb.org`, and the developer contact.
3. Verify `openpb.org` in Google Search Console. Brand verification needs it. Without brand verification, players see only the domain on Google's page, not the name and logo.
4. Audience: choose External, then publish the app to In production.
5. Data Access: add only `openid` and `.../auth/userinfo.email`. Add no sensitive or restricted scope.
6. Clients: create one client of type Web application. Add no JavaScript origins. Add exactly these redirect URIs:
   - `https://app.openpb.org/_allauth/accounts/google/login/callback/`
   - `http://localhost:5173/_allauth/accounts/google/login/callback/`
7. Copy the client id and the secret. Google shows the secret only once, when it is created.

Google compares redirect URIs exactly, and the trailing slash counts. A change takes from 5 minutes to a few hours to work.

The redirect URI is always `FRONTEND_URL` followed by the callback path, whatever host the request names. If `FRONTEND_URL` changes, register the new URI first.

You can also create a separate client for local work, with only the localhost URI. Then the production secret is on no developer's machine, and the production client needs no localhost URI.

### Change the secret

1. Add a second secret to the client in the console.
2. Set `GOOGLE_SECRET` to it and deploy.
3. Check that a sign-in works, then disable the old secret.

A new client id is different: a sign-up waiting for its details and a sign-in waiting at the two-factor step both end, and the player starts again. Connected accounts keep working.

## Local development

1. In `.env`, set `FRONTEND_URL=http://localhost:5173` and the three variables.
2. Run the backend and the PWA, and open the PWA at `http://localhost:5173`. Its dev proxy passes `/_allauth/` to the backend, so the callback reaches Django with the player's session cookie.

The tests never contact Google and need no credentials.

## Turn it on in production

1. In the live app spec, add the three variables at app level, scope `RUN_TIME`, with `GOOGLE_SECRET` as an encrypted secret. Apply them in one change, since settings refuse a half-set provider. To do it in two steps, set both credentials first and `GOOGLE_LOGIN_ENABLED=true` last.
2. Bring `.do/production.yaml` in line in a pull request: the flag and the client id with their values, and `GOOGLE_SECRET` declared as a secret with no value. The deploy workflow uses the live spec, not this file (see [App Platform](../README.md#app-platform)). In the same pull request, change:
   - The Production column of the three rows in the README's table.
   - The two lists of secrets set in the console: the comment at the top of `.do/production.yaml`, and the README paragraph that starts "The spec holds no secret values".
   - `config/tests/test_app_spec.py`: the flag and the client id in `LITERALS`, `GOOGLE_SECRET` in `SECRETS`, and a made-up `GOOGLE_SECRET` in `_bound_env`.
   - The test that keeps Google out of the file (`test_the_production_spec_does_not_turn_google_on` in `apps/accounts/tests/test_social_setup.py`).
3. Check `https://app.openpb.org/_allauth/browser/v1/config`: the list of providers names `google`.
4. Try a sign-up, a sign-in, and a cancelled sign-in. A sign-in that completes also shows that Google accepted the PKCE exchange.

## Turn it off

Set `GOOGLE_LOGIN_ENABLED` to `false`. The credentials can stay.

- Players can no longer sign in, sign up, or connect with Google. A sign-in already on Google's page ends on a 404.
- A sign-up waiting for its details ends, and so does a sign-in waiting at the two-factor step. The player starts again another way.
- A connected Google account stays connected. The player still sees it in settings and can disconnect it.
- Players sign in with their password or passkey. A player with neither sets a password through the emailed reset.
- When Google comes back on, connected accounts work again. A password reset disconnects provider accounts (ADR 0151), so a player who reset theirs may need to connect Google again.

## Troubleshooting

- Google shows `redirect_uri_mismatch`: the URI is not registered exactly. Compare the scheme, host, path, and trailing slash with `FRONTEND_URL` and the callback path. A new URI can take a few hours.
- Google shows `deleted_client`: the client was deleted, perhaps for lack of use. Create a new one, and set both credentials.
- The PWA gets `error=cancelled`: the player cancelled at Google.
- The PWA gets `error=rate_limited`: more than 30 provider sign-ins came back from one IP address in a minute. OPEN sent nothing to Google for this one. Wait a minute, then try again.
- The PWA gets `error=unknown` after Google's page: the exchange with Google failed. A wrong `GOOGLE_SECRET` is one cause. A sign-in finished in another browser, or more than 10 minutes after it began, is another. So is a page reloaded while signing in, or a session that ended meanwhile, such as by a sign-out in another tab or a password change on another device: start again.
- The PWA gets `error=permission_denied`: a connect had no signed-in session, or the Account can no longer use it. The same happens when that Google account was connected or disconnected at the same moment. Sign in, then try again.
- The PWA gets `error=reauthentication_required`: a connect needs a recent reauthentication. The player reauthenticates, then connects again.
- The PWA gets `error=connected_other`: another Account already has that Google account.
- The app does not start and names a `GOOGLE_` variable: one credential is missing, or the flag is on without both.
