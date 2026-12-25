# Social login

Players can sign in to the PWA with a provider account they already have. The providers are Google (#177) and Facebook (#178), each with its own switch. This page tells a maintainer how to set them up, turn them on, and turn them off. The sections before [Facebook](#facebook) are written for Google, and that one says what is the same and what differs. The rules a provider login follows are in [ADR 0151](adr/0151-social-login-shared-setup.md).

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

## Facebook

Facebook is parked since 2026-12-25: Meta does not let the app go live without Business Verification (see [Going live](#going-live)). The code stays in place, turned off. Leave the three variables unset in production.

Facebook is off by default, in every environment, and does not depend on Google. Turn it on in production only after all of these:

- The published Privacy Policy names Facebook.
- The PWA release with the Facebook button is out.
- Meta lets people with no role on the app sign in (see [Going live](#going-live)).

### Facebook settings

| Variable | Value |
| --- | --- |
| `FACEBOOK_LOGIN_ENABLED` | `true` turns Facebook on. Empty or `false` leaves it off. |
| `FACEBOOK_CLIENT_ID` | The Meta app's App ID. |
| `FACEBOOK_SECRET` | The Meta app's App Secret. Never commit it. |

Settings refuse a half-set Facebook as they do a half-set Google.

### What OPEN asks Facebook for

- The permissions `email` and `public_profile` only. With them, OPEN requests two fields: the account's id and its address. It requests no name and no picture.
- The Graph API version v26.0, on every URL. allauth's own default has expired.
- A proof made with the App Secret (`appsecret_proof`) goes with the profile request.
- No PKCE. Facebook's token request is a GET, and allauth leaves the PKCE verifier out of a GET.

These are fixed in `config/settings.py` (`FACEBOOK_PROVIDER_OPTIONS`). OPEN keeps no Facebook token.

The App Secret, the code, and the token travel in the query of OPEN's requests to Facebook, because the Graph API takes them there. OPEN's logs and Sentry replace them with `[Filtered]`.

### Facebook addresses

The rules in [Email addresses](#email-addresses) hold: a Facebook address never signs in to an existing Account. Two things differ:

- OPEN never counts a Facebook address as verified, because Facebook does not say that it is. Every new player who signs up with Facebook gets OPEN's verification email, and has a player record only after using its link.
- Facebook may send no address: the account has none, or the player declined to share it. The player then types one in the signup form, and verifies it the same way.

### Set up the Meta app

Meta changes its dashboard often, so menu names may differ.

1. Create the app at [Meta for Developers](https://developers.facebook.com/apps), from an account an OPEN maintainer controls. Choose the use case for Facebook Login (authenticate and request data from users).
2. App settings, Basic:
   - Name `OPEN`, the contact email, and the app domain `openpb.org`.
   - Privacy policy `https://openpb.org/privacy/`, and the terms link as published there.
   - Data Deletion: choose the instructions URL and give `https://openpb.org/privacy/#deleting-your-account`. Meta accepts an instructions URL or a callback. One is enough, so OPEN has no callback.
3. App settings, Advanced: turn on Require App Secret.
4. Facebook Login settings:
   - On: Client OAuth login, Web OAuth login, Enforce HTTPS, and Use Strict Mode for redirect URIs.
   - Off: Embedded Browser OAuth Login, and Login with the JavaScript SDK.
   - Valid OAuth Redirect URIs, exactly this one: `https://app.openpb.org/_allauth/accounts/facebook/login/callback/`
5. Permissions: only `email` and `public_profile`.
6. Copy the App ID and the App Secret from App settings, Basic.

Strict mode compares the redirect URI exactly, and the trailing slash counts. As with Google, the URI is `FRONTEND_URL` followed by the callback path.

### Going live

Meta says `email` and `public_profile` need no App Review. Both still start at Standard Access, which works only for people with a role on the app. Everyone else needs both of these:

- Advanced Access to the two permissions.
- The app live (published).

Meta's page on access levels says that Advanced Access requires Business Verification. The dashboard agreed on 2026-12-25: with everything else done, the Publish button stayed greyed out, and Business Verification was the only requirement left. The app is connected to a business portfolio. For the verification, Meta recommended an IRS letter that confirms an EIN (a federal tax ID). OPEN has no legal entity, so Facebook is parked.

Take it up again when one of these holds:

- OPEN has a legal entity, formed for its own reasons and not for this.
- The maintainers agree that one of them verifies as a person. The dashboard mentions this, but nobody has checked what it asks for or whether it is enough for these two permissions.
- Meta lets an app with no business portfolio go live. Nobody has tried this. It means a new Meta app, which is safe only while no player has connected Facebook (see [Change the App Secret or the app](#change-the-app-secret-or-the-app)).

Until then, people with a role on the app can still test the sign-in.

Once an app has Advanced Access, Meta asks for a Data Use Checkup every year. Missing it can end the access.

### Local development with Facebook

Create a separate test app, so the production secret is on no developer's machine. Meta's pages do not say how strict mode treats `localhost`: see what the test app's dashboard accepts. Then follow [Local development](#local-development) with the three `FACEBOOK_` variables. Someone with a role on the test app can sign in while it is not live.

### Turn Facebook on in production

1. In the live app spec, add the three variables at app level, scope `RUN_TIME`, with `FACEBOOK_SECRET` as an encrypted secret. Apply them in one change, or set both credentials first and `FACEBOOK_LOGIN_ENABLED=true` last.
2. Bring `.do/production.yaml` in line in a pull request: the flag and the App ID with their values, and `FACEBOOK_SECRET` declared as a secret with no value. In the same pull request, change:
   - The Production column of the three rows in the README's table.
   - The two lists of secrets set in the console: the comment at the top of `.do/production.yaml`, and the README paragraph that starts "The spec holds no secret values".
   - `config/tests/test_app_spec.py`: the flag and the App ID in `LITERALS`, `FACEBOOK_SECRET` in `SECRETS`, and a made-up `FACEBOOK_SECRET` in `_bound_env`.
   - The test that keeps Facebook out of the file: remove `test_the_production_spec_does_not_turn_facebook_on` from `apps/accounts/tests/test_social_facebook.py`.
3. Check `https://app.openpb.org/_allauth/browser/v1/config`: the list of providers names `facebook`.
4. Try a sign-up, a sign-in, and a cancelled sign-in, with a Facebook account that has no role on the app. A sign-in that completes also shows that Meta accepts the version OPEN sends.
5. Try a sign-in on a phone with the Facebook app installed. The link may open in that app, and the sign-in must still end in the PWA.

### Turn Facebook off

Set `FACEBOOK_LOGIN_ENABLED` to `false`. The credentials can stay. Everything in [Turn it off](#turn-it-off) holds for Facebook too.

### Change the App Secret or the app

- A new App Secret for the same app: set `FACEBOOK_SECRET` and deploy, then check that a sign-in works. Connected accounts keep working. Facebook sign-ins can fail with `error=unknown` between the reset at Meta and the deploy.
- A new Meta app (a new App ID): connected Facebook accounts stop matching. Facebook gives each app its own id for a person, so the new app gets another id than the one OPEN stored. A sign-up or sign-in that waits ends, as with Google. Players sign in another way, then connect Facebook again. Someone with no password sets one through the emailed reset first. Do not replace the app unless there is no other way.

### Check the Graph API version every year

A Graph API version lasts about two years. v26.0 came out on 2026-07-29, and Meta gave no end date for it on 2026-12-25. After a version ends, Meta [answers its calls with the next usable one](https://developers.facebook.com/docs/graph-api/guides/versioning/), so sign-ins can keep working and give no sign of it.

1. Look it up in [Meta's list of versions](https://developers.facebook.com/docs/graph-api/changelog/versions/).
2. To move to a newer one, change `VERSION` in `FACEBOOK_PROVIDER_OPTIONS`, and the tests that name it.
3. Try a sign-in with the new version before the release.

### Troubleshooting Facebook

The `error` values in [Troubleshooting](#troubleshooting) mean the same with Facebook. Also:

- Facebook refuses the redirect URI: it is not in Valid OAuth Redirect URIs exactly. Compare the scheme, host, path, and trailing slash.
- Only people with a role on the app can sign in: the app is not live, or the two permissions have only Standard Access.
- The PWA gets `error=unknown` for every player: the App Secret is wrong, Meta ended the app's access, or Meta now answers with a newer Graph API version that changed something.
- A connected player gets the signup form: the Meta app was replaced, or the player used another Facebook account.
- The app does not start and names a `FACEBOOK_` variable: one credential is missing, or the flag is on without both.
