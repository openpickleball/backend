# Environment variables

Every variable that `config/settings.py` and `gunicorn.conf.py` read is in the table below. `config/tests/test_env_var_table.py` fails when settings read a variable the table leaves out, when a row names a variable nothing reads, or when the table and `.do/production.yaml` disagree. Add a row in the same pull request as a new variable.

Where each value is set:

- **Local development:** `.env` (copy `.env.example`, which lists every variable below) or your shell, which wins over the file. `PORT` and `WEB_CONCURRENCY` come from the shell only.
- **Production:** the app-level `envs` in `.do/production.yaml`, every one `RUN_TIME`, and the `migrate` job's own `envs`, which hold only `DIRECT_DATABASE_URL` (ADR 0087). In the Production column, `spec` means the spec holds the value, `bound` that App Platform fills it from the spec's database component, `console` that the spec declares it `type: SECRET` with no value and a maintainer sets it in the App Platform console (see [Before the first deploy](deployment.md#before-the-first-deploy)), `App Platform` that the platform sets it, `default` that production leaves it unset, `image` that the production image sets it at build time (the `SENTRY_RELEASE` build argument in the `Dockerfile`, which the Publish image workflow sets to the commit, so Sentry events name it; a local build without it leaves it empty), and `never` that settings refuse to start when it has a value.
- **CI:** the `test-checks` job in `.github/workflows/ci.yml` sets made-up production-like values for its deploy check. They are not secrets.
- **GitHub environments:** the Deploy workflow (`.github/workflows/deploy.yml`, #63) uses the `production` environment. It holds the secret `DIGITALOCEAN_ACCESS_TOKEN` (a DigitalOcean token with the scopes listed next) and the variable `DIGITALOCEAN_APP_ID` (the production app's id, not a secret). Create the token as a custom-scoped token with exactly these scopes and nothing else: `app:read` and `app:update`; `actions:read`, `regions:read`, and `sizes:read`, which `app:update` requires; and `database:read` and `database:update`. DigitalOcean lists the database scopes as optional for `app:update`. The app spec attaches the managed Postgres and Valkey clusters (`databases:` in `.do/production.yaml`), and the first release's Deploy run (`v0.1.0`) failed to apply the spec without these scopes. If a deploy fails because the token lacks a scope, create a new token with the full list, set it as the new value of `DIGITALOCEAN_ACCESS_TOKEN` in the `production` environment, then delete the old token in DigitalOcean. The environment needs required reviewers and a deployment rule that allows only `v*` tags. Its "Prevent self-review" setting is optional: while it is off, a single maintainer can push a tag and approve their own deploy, and turning it on needs a second reviewer. A tag push runs `deploy.yml` as it is at the tagged commit, so a repository tag ruleset on `v*` must restrict who creates tags and block their update and deletion. No repository-level secret or variable is needed: the workflows' own `GITHUB_TOKEN` pushes and reads the image on GHCR. Settings never read any of these.

No secret is committed. `.env` is ignored by git, `.env.example` holds placeholders only, the spec declares secrets without values, and the image never contains a `.env` (see [Production image](deployment.md#production-image)). Every example below is a made-up placeholder; secrets show only `<angle brackets>`. In the Required column, `DEBUG off` means settings refuse to start without it when `DJANGO_DEBUG` is off.

| Variable | Purpose | Required | Secret | Example | Production |
| --- | --- | --- | --- | --- | --- |
| `DJANGO_DEBUG` | Debug mode. Off unless a true value. | no | no | `false` | spec |
| `OPEN_SANDBOX` | A local partner sandbox (#74, ADR 0114, `docs/partners/sandbox.md`). Off unless a true value. With `DJANGO_DEBUG` off it stops startup. | no | no | `false` | never |
| `DJANGO_SECRET_KEY` | Django's signing key. With DEBUG on and empty, a development-only key is used. | DEBUG off | yes | `<long random key>` | console |
| `DJANGO_ALLOWED_HOSTS` | Hosts Django answers on, comma-separated. Empty answers none with DEBUG off. | no | no | `api.example.org,app.example.org` | spec |
| `ADMIN_URL` | The admin's private path (ADR 0045). Empty with DEBUG on means `admin/`. | DEBUG off | yes | `<private-path>/` | console |
| `ADMIN_SESSION_SECONDS` | How long after its latest MFA step a staff session opens the admin. Only a passkey step counts while `ADMIN_REQUIRE_PASSKEY` is on. Default 3600. | no | no | `3600` | default |
| `ADMIN_REAUTHENTICATION_SECONDS` | How recent that step must be for an admin write. Default 300, or the session if lower. | no | no | `300` | default |
| `FIELD_ENCRYPTION_KEYS` | Fernet keys that encrypt personal data fields and stored secrets, newest first (ADR 0046). | DEBUG off | yes | `<newest Fernet key>,<older Fernet key>` | console |
| `VAPID_PRIVATE_KEY` | The key that signs web push (ADR 0075): urlsafe base64 of a raw 32-byte P-256 private key. Empty with DEBUG on turns push off. | DEBUG off | yes | `<VAPID private key>` | console |
| `VAPID_SUBJECT` | The contact push services see: a `mailto:` address or an https URL. Required with a key. Not secret, but set in the console with the key. | DEBUG off | yes | `mailto:<contact address>` | console |
| `DATABASE_URL` | Postgres, or its connection pool in transaction mode (ADR 0038). With `DJANGO_DEBUG` off and a host other than `localhost` or a loopback IP, needs a password and `sslmode=require` (ADR 0087). | yes | yes | `postgres://open_app:<password>@<host>:25061/open-pool?sslmode=require` | console |
| `DIRECT_DATABASE_URL` | The database itself when `DATABASE_URL` is a pool; `migrate` uses it. Non-blank turns on pooled mode. Same TLS and password rule as `DATABASE_URL`. Production sets it on the `migrate` job only (ADR 0087). | no | yes | `postgres://open:<password>@<host>:25060/open?sslmode=require` | bound |
| `DATABASE_POOLED` | True when `DATABASE_URL` is a pool in transaction mode: pooled mode without `DIRECT_DATABASE_URL` (ADR 0038, ADR 0087). False with a `DIRECT_DATABASE_URL` stops startup. | no | no | `true` | spec |
| `REDIS_URL` | Valkey: the cache and the Celery broker (ADR 0006). `rediss://` for TLS. With `DJANGO_DEBUG` off and a host other than `localhost` or a loopback IP, needs `rediss://` and a password (ADR 0087). | yes | yes | `rediss://default:<password>@<host>:6379/0` | bound |
| `PGHOSTADDR` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `PGSERVICE` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `PGSERVICEFILE` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `CELERY_BROKER_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_BROKER_READ_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_BROKER_WRITE_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_RESULT_BACKEND` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `FRONTEND_URL` | The web app's origin, where links in account and match emails open. The OAuth server metadata is served only on this origin (ADR 0190). https with DEBUG off. | yes | no | `https://app.example.org` | spec |
| `BACKEND_URL` | The API's public origin. Emails load the OPEN logo from its `/static/` path (ADR 0044, ADR 0104), and the served OpenAPI document names it as its server (ADR 0129). https with DEBUG off. Empty means emails show the OPEN wordmark as text and no image, and the document names no server. When set, `/api/v1/docs` on any other host redirects to the same path on it (hosts only: a scheme difference, as behind a local TLS tunnel, is served, not redirected), so the page and its document share an origin and Try it out is not blocked (production's `app.openpb.org/api/v1/docs` goes to `api.openpb.org`). Locally, leave it empty or set it to the origin you open the page on. A tunnel or proxy that rewrites the `Host` header (for example to `localhost:8000`) makes the page redirect to `BACKEND_URL` on every visit, so leave it empty in that setup. With `DJANGO_DEBUG` on and an https `BACKEND_URL`, the page opened over plain http is served, but Try it out calls the https server the document names. | no | no | `https://api.example.org` | spec |
| `CORS_ALLOWED_ORIGINS` | Exact browser origins allowed to call `/api/` and `/_allauth/`, comma-separated. Empty allows none. | no | no | `https://app.example.org` | default |
| `CSRF_TRUSTED_ORIGINS` | Extra origins the CSRF check trusts, comma-separated, https with DEBUG off. Empty trusts none. | no | no | `https://app.example.org` | default |
| `CSP_REPORT_ONLY` | Content Security Policy mode (ADR 0040). Empty means report-only with DEBUG on, enforced with it off. | no | no | `false` | default |
| `WEBAUTHN_RP_ID` | The passkey relying party ID (ADR 0056). Default `openpb.org`. | no | no | `example.org` | default |
| `WEBAUTHN_ALLOWED_ORIGINS` | Exact origins passkeys may be used from, https with DEBUG off. Empty means `FRONTEND_URL`. | no | no | `https://app.example.org` | default |
| `ADMIN_WEBAUTHN_ORIGIN` | The admin's exact origin, https with DEBUG off, where active staff may use a passkey (ADR 0158). Empty means the admin takes only codes. | no | no | `https://api.example.org` | spec |
| `ADMIN_REQUIRE_PASSKEY` | Whether the admin takes only a passkey, never a code (ADR 0158). Needs `ADMIN_WEBAUTHN_ORIGIN`, or startup stops. Empty means false. Read `docs/runbook.md` before you turn it on. | no | no | `true` | default |
| `OPEN_PEAK_RATING_WINDOW_DAYS` | How many days a player's window peak goes back, by the date a match was played (#174), 1 to 36500. Default 365. | no | no | `365` | default |
| `OPEN_PUBLIC_PROFILE_URL` | The base of the rating lookup's `profile_url`. Default `https://app.openpb.org/players/`. | no | no | `https://app.example.org/players/` | default |
| `SECURITY_TXT_CONTACT` | The contact in `/.well-known/security.txt`. The email change and sign-in change notices also show it as plain text; an https value makes them show the default's address instead. Default `mailto:security@openpb.org`. | no | no | `mailto:security@example.org` | default |
| `SECURITY_TXT_CANONICAL` | The canonical URL in `/.well-known/security.txt`. Empty means the request's URL. | no | no | `https://api.example.org/.well-known/security.txt` | default |
| `EMAIL_BACKEND` | Django email backend path (ADR 0016). Empty with DEBUG on prints to the console. | DEBUG off | no | `anymail.backends.resend.EmailBackend` | spec |
| `RESEND_API_KEY` | Resend's API key, read when `EMAIL_BACKEND` is Resend's. | Resend, DEBUG off | yes | `<Resend API key>` | console |
| `DEFAULT_FROM_EMAIL` | The sender of every message. Empty with DEBUG on means `OPEN <noreply@localhost>`. | DEBUG off | no | `OPEN <noreply@mail.example.org>` | spec |
| `EMAIL_DAILY_BUDGET` | Emails a day, counted per UTC day in Valkey (#37, ADR 0127). Match notice digests and rating change emails wait for the next day near it; other emails always send. 1 to 1000000. Empty means 100. | no | no | `100` | default |
| `EMAIL_DIGEST_RESERVE` | Sends of the daily budget kept for emails that never wait: match notice digests and rating change emails stop at the budget less this. 0 to one less than the budget. Empty means 20, or one less than a budget under 21. | no | no | `20` | default |
| `EMAIL_BUDGET_WARNING_PERCENT` | Percent of the daily budget at which a warning is logged and a Sentry event is sent, once a day, and from which the Delivery tab of the Operations page shows a warning. The monthly budget uses the same percent. 1 to 100. Empty means 80. | no | no | `80` | default |
| `EMAIL_MONTHLY_BUDGET` | Emails a month that the provider's plan allows (#955). It only sends alerts, at the percent above and at the budget, once a UTC month each for the same budget: no email waits for it. 1 to 1000000. Empty means 3000. | no | no | `3000` | default |
| `CLIENT_IP_HEADER` | The header the proxy sets to the client IP, for throttling. Default `do-connecting-ip`. | no | no | `do-connecting-ip` | default |
| `API_ACCOUNT_THROTTLE_PER_MINUTE` | API requests per Account per minute (ADR 0030), without those of the player's AI assistants. Default 120. | no | no | `120` | default |
| `API_ACCOUNT_THROTTLE_PER_DAY` | API requests per Account per day. Default 10000. | no | no | `10000` | default |
| `API_CLIENT_IP_THROTTLE_PER_MINUTE` | API requests per client IP per minute. Default 60. | no | no | `60` | default |
| `API_CLIENT_IP_THROTTLE_PER_DAY` | API requests per client IP per day. Default 3000. | no | no | `3000` | default |
| `API_PARTNER_THROTTLE_PER_MINUTE` | Partner API requests per Partner Application per minute, across all of its tokens (#119). Default 120. | no | no | `120` | default |
| `API_PARTNER_THROTTLE_PER_DAY` | Partner API requests per Partner Application per day, across all of its tokens. Default 10000. | no | no | `10000` | default |
| `OPEN_RATING_DELAY_THRESHOLD_SECONDS` | How long the oldest change not yet in ratings may wait before the public rating status reports `delayed` (ADR 0069), 60 to 86400. Default 3600. | no | no | `3600` | default |
| `OPEN_EMAIL_DELAY_THRESHOLD_SECONDS` | How long the oldest queued email may wait before the public email status reports `delayed` (ADR 0112), 1500 to 86400. Default 1800. | no | no | `1800` | default |
| `OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS` | How long a due webhook event may wait, with its endpoint neither tried nor resting, before the public webhook status reports `delayed` (ADR 0112), 2400 to 86400. Default 3600. | no | no | `3600` | default |
| `API_ORGANIZER_REPORT_THROTTLE_PER_DAY` | Organizer Reports per Account per day (ADR 0037). Default 5. | no | no | `5` | default |
| `API_CLUB_REPORT_THROTTLE_PER_DAY` | Club Reports per Account per day (ADR 0171). Default 5. | no | no | `5` | default |
| `API_CLUB_PICTURE_THROTTLE_PER_DAY` | Club picture uploads per Account per day (ADR 0172). Default 10. | no | no | `10` | default |
| `API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY` | Reports of Club pictures per Account per day (ADR 0172). Default 5. | no | no | `5` | default |
| `API_DATA_EXPORT_THROTTLE_PER_DAY` | Data export requests per Account per day (ADR 0051). Default 3. | no | no | `3` | default |
| `API_ASSISTANT_THROTTLE_PER_MINUTE` | Reads with an AI assistant's API token for one player per minute, over all of the player's assistants, counted apart from the player's own requests in the app (#946, ADR 0192). Default 30. | no | no | `30` | default |
| `API_ASSISTANT_THROTTLE_PER_DAY` | The same per day. Default 1000. | no | no | `1000` | default |
| `API_LINKED_APPS_THROTTLE_PER_MINUTE` | Reads of a player's linked apps per session per minute, and the same number of removals, each counted apart (ADR 0191). Default 30. | no | no | `30` | default |
| `API_LINKED_APPS_THROTTLE_PER_DAY` | The same per day. Default 500. | no | no | `500` | default |
| `API_PROFILE_PICTURE_THROTTLE_PER_DAY` | Profile picture uploads per Account per day (ADR 0107). Default 10. | no | no | `10` | default |
| `API_PICTURE_REPORT_THROTTLE_PER_DAY` | Profile picture reports per Account per day (ADR 0107). Default 5. | no | no | `5` | default |
| `PROFILE_PICTURES_BUCKET` | The private Space that holds profile pictures and Club pictures. Empty means local files under `var/profile-pictures` with DEBUG on (development); with DEBUG off, empty makes every picture call fail, uploads with 503 (ADR 0174), and any of the other four without it stops startup. Once a picture was stored, keep all five picture storage variables set: removed pictures are deleted from the Space only while it is reachable. | no | no | `open-pictures` | spec |
| `PROFILE_PICTURES_REGION` | The Space's region. Optional. | no | no | `nyc3` | spec |
| `PROFILE_PICTURES_ENDPOINT_URL` | The Space's endpoint, an exact https origin. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | no | `https://nyc3.digitaloceanspaces.com` | spec |
| `PROFILE_PICTURES_ACCESS_KEY_ID` | The Space's access key ID. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | yes | `<Spaces access key ID>` | console |
| `PROFILE_PICTURES_SECRET_ACCESS_KEY` | The Space's secret key. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | yes | `<Spaces secret key>` | console |
| `GOOGLE_LOGIN_ENABLED` | Turns on Sign in with Google (#177, ADR 0151, [docs/social-login.md](social-login.md)). Default off. Needs both credentials below. | no | no | `false` | spec |
| `GOOGLE_CLIENT_ID` | The Google OAuth client's id. Set it and `GOOGLE_SECRET` together, or neither. | no | no | `<number>-<name>.apps.googleusercontent.com` | spec |
| `GOOGLE_SECRET` | The Google OAuth client's secret. | no | yes | `<Google client secret>` | console |
| `FACEBOOK_LOGIN_ENABLED` | Turns on Sign in with Facebook (#178, ADR 0151, [docs/social-login.md](social-login.md#facebook)). Default off. Needs both credentials below. | no | no | `false` | default |
| `FACEBOOK_CLIENT_ID` | The Meta app's App ID. Set it and `FACEBOOK_SECRET` together, or neither. | no | no | `<App ID>` | default |
| `FACEBOOK_SECRET` | The Meta app's App Secret. | no | yes | `<App Secret>` | default |
| `API_ORGANIZER_INVITE_THROTTLE_PER_DAY` | Organizer invites per Account per day (ADR 0054). Default 20. | no | no | `20` | default |
| `API_CLUB_INVITE_THROTTLE_PER_DAY` | Club admin invites per Account per day (ADR 0055). Default 20. | no | no | `20` | default |
| `API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR` | Evidence check runs per Organizer per hour (#373), and per Account over all its Organizers at this times `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` (#889), counted after the admin check. Default 5. | no | no | `5` | default |
| `API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY` | New verification requests per Organizer per day (#687), and per Account over all its Organizers at this times `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` (#889), counted after the admin check and the 409s. Default 5. | no | no | `5` | default |
| `EMBED_CARD_THROTTLE_PER_MINUTE` | Requests per client IP per minute to the rating card (#96, ADR 0140), in place of the client IP throttle. Default 300. | no | no | `300` | default |
| `EMBED_CARD_THROTTLE_PER_DAY` | Requests per client IP per day to the rating card. Default 20000. | no | no | `20000` | default |
| `API_RANKING_THROTTLE_PER_MINUTE` | Requests per Account per minute to the player rankings at `/api/v1/rankings` (ADR 0074), in place of the Account throttle. A Club's ranking counts in the fixed limits of the Club's member list instead (ADR 0175). Default 30. | no | no | `30` | default |
| `API_RANKING_THROTTLE_PER_DAY` | The same per Account per day. Default 300. | no | no | `300` | default |
| `API_RATING_SIMULATION_THROTTLE_PER_MINUTE` | Score simulation requests per Account per minute (ADR 0160), in place of the Account throttle. Default 10. | no | no | `10` | default |
| `API_RATING_SIMULATION_THROTTLE_PER_DAY` | Score simulation requests per Account per day. Default 100. | no | no | `100` | default |
| `RANKING_PAGE_SIZE` | The most entries one ranking page holds, and its default size (ADR 0074), a Club's ranking included. Default 25. | no | no | `25` | default |
| `RANKING_DEPTH` | How deep any ranking goes, a Club's included: offset plus limit may not pass it. Default 100. | no | no | `100` | default |
| `RANKING_AREA_MINIMUM` | The fewest entries a ranking with a region or city needs before it lists anyone. A Club's ranking has no minimum. Default 5. | no | no | `5` | default |
| `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS` | How long an OAuth access token lives, 60 to 3600 seconds (#28). Default 3600. | no | no | `3600` | default |
| `OAUTH_REFRESH_TOKEN_EXPIRE_DAYS` | How long a refresh token lives after its access token expires, 1 to 36500 days. Default 30. | no | no | `30` | default |
| `OAUTH_TOKEN_THROTTLE_PER_MINUTE` | Requests per client IP per minute to `/oauth/authorize/`, `/oauth/token/`, and `/oauth/revoke_token/` together, and, in a count of its own, requests to `/oauth/exchange/` without the MCP server's secret (ADR 0189). A live code or refresh token of an AI assistant is not counted by IP first. Default 30. | no | no | `30` | default |
| `OAUTH_TOKEN_THROTTLE_PER_DAY` | Requests per client IP per day to `/oauth/authorize/`, `/oauth/token/`, and `/oauth/revoke_token/` together, and, in a count of its own, requests to `/oauth/exchange/` without the MCP server's secret (ADR 0189). A live code or refresh token of an AI assistant is not counted by IP first. Default 1000. | no | no | `1000` | default |
| `OAUTH_ASSISTANT_THROTTLE_PER_MINUTE` | Tokens one AI assistant may get per minute, for all its players together. Default 600. | no | no | `600` | default |
| `OAUTH_ASSISTANT_THROTTLE_PER_DAY` | Tokens one AI assistant may get per day, for all its players together. Default 100000. | no | no | `100000` | default |
| `OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE` | Token requests one player may make per minute through one AI assistant. Default 10. | no | no | `10` | default |
| `OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY` | Token requests one player may make per day through one AI assistant. Default 100. | no | no | `100` | default |
| `TOKEN_EXCHANGE_THROTTLE_PER_MINUTE` | Token exchanges of OPEN's MCP server for one player per minute, over all of the player's assistants (#945, ADR 0189). Default 60. | no | no | `60` | default |
| `TOKEN_EXCHANGE_THROTTLE_PER_DAY` | The same per day. Default 3000. | no | no | `3000` | default |
| `PASSWORD_MIN_LENGTH` | The shortest password allowed, 8 to 128 (ADR 0047). Default 8. | no | no | `8` | default |
| `PASSWORD_BREACH_TIMEOUT_SECONDS` | The longest wait on the breached password check, 1 to 10. Default 3. | no | no | `3` | default |
| `SESSION_MAX_AGE_DAYS` | A signed-in session's lifetime. Default 30. | no | no | `30` | default |
| `SESSION_IDLE_DAYS` | Days unused before a signed-in session ends. Default 7. | no | no | `7` | default |
| `ORGANIZER_SESSION_MAX_AGE_DAYS` | Session lifetime for Organizer members and Club Roles (ADR 0057). Default 7, or `SESSION_MAX_AGE_DAYS` when lower. | no | no | `7` | default |
| `ORGANIZER_SESSION_IDLE_DAYS` | Idle limit for Organizer members and Club Roles. Default 1. | no | no | `1` | default |
| `SIGN_IN_DEVICE_COOKIE_DAYS` | How long a browser or app is remembered for sign-in emails. Default 365. | no | no | `365` | default |
| `TERMS_OF_SERVICE_VERSION` | The Terms of Service version sign-up requires (ADR 0026). Raising it holds every Account on the API until it accepts (ADR 0082). Default in settings. | no | no | `10` | default |
| `PRIVACY_POLICY_VERSION` | The Privacy Policy version sign-up requires (ADR 0026). Raising it holds every Account on the API until it accepts (ADR 0082). Default in settings. | no | no | `32` | default |
| `MATCH_CONFIRMATION_EXPIRY_DAYS` | Days before a pending match is voided (ADR 0013). Default 30. | no | no | `30` | default |
| `MATCH_DISPUTE_EXPIRY_DAYS` | Days a disputed match, or a dispute of an organizer's void (ADR 0131), waits for a resolution (ADR 0034). Default 30. | no | no | `30` | default |
| `MATCH_DUPLICATE_HOLD_DAYS` | Days a possible duplicate flag stays open (ADR 0034). Default 14. | no | no | `14` | default |
| `UNUSUAL_SUBMISSION_FIRST_MATCHES` | Unusual submission flag: an Organizer's first matches (ADR 0049). Default 25. | no | no | `25` | default |
| `UNUSUAL_SUBMISSION_BATCH_SIZE` | Unusual submission flag: matches in one upload. Default 100. | no | no | `100` | default |
| `UNUSUAL_SUBMISSION_DAILY_MATCHES` | Unusual submission flag: a submitter's matches in one UTC day. Default 200. | no | no | `200` | default |
| `UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES` | Unusual submission flag: a player's matches on one date (ADR 0052). Default 30. | no | no | `30` | default |
| `ORGANIZER_TRIAL_MATCHES` | Confirmed matches a new Organizer's trial needs before it ends (ADR 0064). Default 25. | no | no | `25` | default |
| `ORGANIZER_TRIAL_DAYS` | Days since verification before a new Organizer's trial can end (ADR 0064). Default 30. | no | no | `30` | default |
| `ORGANIZER_TRIAL_DAYS_BASIC` | The shortest trial, in days, for an Organizer verified on basic evidence (#372, ADR 0064); at least `ORGANIZER_TRIAL_DAYS`. Default 90. | no | no | `90` | default |
| `PARTNER_TRIAL_MATCHES` | Confirmed direct matches a Partner Application's trial needs before it ends (ADR 0128). Default 25. | no | no | `25` | default |
| `PARTNER_TRIAL_DAYS` | Days since its direct submission approval before a Partner Application's trial can end (ADR 0128). Default 30. | no | no | `30` | default |
| `PARTNER_REVIEW_FLAG_COUNT` | Unusual submission flags on a Partner Application's direct matches in the review window, first matches flags left out, that open an app review (#560, ADR 0128). Default 3. | no | no | `3` | default |
| `ORGANIZER_REVIEW_WINDOW_DAYS` | Days back the moderator review counts disputes and flags, and the window for the Re-review flag count (#394) and the app review flag count (#560). Default 90. | no | no | `90` | default |
| `ORGANIZER_VERIFICATION_REQUEST_DAYS` | Days an Organizer has to answer a moderator's question before its verification request closes (#394). Default 14. | no | no | `14` | default |
| `ORGANIZER_REREVIEW_FLAG_COUNT` | Unusual submission flags in the review window, first matches flags left out, that put a verified Organizer back into review (#394). Default 3. | no | no | `3` | default |
| `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` | Organizers an Account may be an admin of. Default 5. | no | no | `5` | default |
| `ORGANIZER_OPEN_INVITES_LIMIT` | Unexpired invites an Organizer may have. Default 50. | no | no | `50` | default |
| `ORGANIZER_INVITE_DAYS` | Days an Organizer invite link works. Default 7. | no | no | `7` | default |
| `ORGANIZER_STEP_UP_SECONDS` | How recent a second factor step must be for an authority change, a results upload, or its preview (ADR 0057). Default 300. | no | no | `300` | default |
| `ORGANIZER_NEW_MEMBER_HOLD_HOURS` | Hours a new Organizer member waits for authority. Default 24; 0 turns it off. | no | no | `24` | default |
| `CLUB_CREATE_LIMIT_PER_ACCOUNT` | Clubs an Account may be an admin of (ADR 0055). Default 5. | no | no | `5` | default |
| `CLUB_OPEN_INVITES_LIMIT` | Unexpired invites a Club may have. Default 50. | no | no | `50` | default |
| `CLUB_INVITE_DAYS` | Days a Club invite link works. Default 7. | no | no | `7` | default |
| `PARTNER_APPLICATIONS_PER_ACCOUNT` | Partner Applications an Account may own that are not revoked before registering another is refused. Default 5. | no | no | `5` | default |
| `PARTNER_CLIENT_SECRET_OVERLAP_HOURS` | Hours a Partner Application's previous client secret still works after its owner rotates it (#118). 0 ends it at rotation. Default 24. | no | no | `24` | default |
| `WEBHOOK_ENDPOINTS_PER_APPLICATION` | Webhook endpoints a Partner Application may keep before creating another is refused (#84). Default 5. | no | no | `5` | default |
| `WEBHOOK_SECRET_OVERLAP_HOURS` | Hours a webhook endpoint's old signing secret stays valid after a rotation (#84). 0 ends it at rotation. Default 24. | no | no | `24` | default |
| `WEBHOOK_MAX_ATTEMPTS` | Times OPEN tries to send one webhook event (#86), 1 to 10. With 8 tries the last one comes 18 to 23 hours after the first. Default 8. | no | no | `8` | default |
| `WEBHOOK_DISABLE_AFTER_FAILED_EVENTS` | Webhook events that must have ended without delivery before OPEN turns off an endpoint that gave no 2xx for 72 hours (#87), 1 to 100. They must also have ended on 3 different days. Default 5. | no | no | `5` | default |
| `API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE` | Webhook URL checks that resolve a name, per Partner Application per minute (#84), counted after the ownership check. Default 5. | no | no | `5` | default |
| `API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY` | The same, per day. Default 50. | no | no | `50` | default |
| `SENTRY_DSN` | Sentry's project DSN (#65). Empty means Sentry is off and nothing is sent. | no | yes | `https://<public key>@<host>/<project id>` | console |
| `SENTRY_ENVIRONMENT` | The environment events carry. Empty means `development` with DEBUG on, `production` with it off. | no | no | `production` | default |
| `SENTRY_RELEASE` | The release events carry: the full commit SHA the image was built from. Empty means none. | no | no | `0123456789abcdef0123456789abcdef01234567` | image |
| `SENTRY_TRACES_SAMPLE_RATE` | The share of requests and tasks traced, 0 to 1. Default 0.05. | no | no | `0.05` | default |
| `SENTRY_ENABLE_LOGS` | Sends a copy of the runtime log lines to Sentry (ADR 0183). Default off. Production turns it on when the pilot opens: see [the runbook](runbook.md#turn-on-sentry-logs). | no | no | `false` | default |
| `STATUS_CHECKS_ALERT_ENABLED` | Turns on the alert for stopped checks of the public status page (#544, ADR 0112): the worker reads GitHub's public API every 15 minutes. The alert goes out through Sentry. Default off: no request is made. | no | no | `false` | spec |
| `OPERATIONS_APP_PLATFORM_URL` | The link to the app in App Platform on the staff Operations pages (#806), an https URL. Empty leaves it out. It holds an app id. | no | yes | `https://cloud.example.org/apps/<app id>` | console |
| `OPERATIONS_SENTRY_URL` | The same, to the project in Sentry. It holds account names. | no | yes | `https://<organization>.example.org/issues/` | console |
| `OPERATIONS_STATUS_URL` | The same, to the public status page. | no | no | `https://status.example.org/` | spec |
| `OPERATIONS_RUNBOOK_URL` | The same, to `docs/runbook.md`. A warning, a problem, or "Unavailable" links to its section there. | no | no | `https://code.example.org/docs/runbook.md` | spec |
| `OPERATIONS_POSTGRES_DISK_GIB` | The size of the Postgres cluster's disk in whole GiB, 1 to 100000, for the same pages (#809). Empty means not known: the pages then show the size of the database without a limit. Change it when the cluster grows. | no | no | `10` | spec |
| `OPERATIONS_VALKEY_MEMORY_GIB` | The same, for the memory of the Valkey cluster. Used only when Valkey gives no limit itself. | no | no | `1` | spec |
| `PORT` | gunicorn's port. Default 8000. Process environment only. | no | no | `8000` | App Platform |
| `WEB_CONCURRENCY` | gunicorn worker processes. Default 2. Process environment only. | no | no | `2` | default |

`.env.example` explains each value's format and range, and `.claude/rules/settings.md` gives the details. These are not read from the environment:

- OAuth scopes, grant types, PKCE, the code lifetime (60 seconds), and the refresh token grace period (0) are fixed in `OAUTH2_PROVIDER` in `config/settings.py` (#28, #75), and so are Log in with OPEN's pending request lifetime and the PWA's sign-in and consent routes (ADR 0115), not read from the environment.
- Social login's rules (#176, ADR 0151) are fixed in `config/settings.py`, not read from the environment: Google's scopes, PKCE, and online access (`GOOGLE_PROVIDER_OPTIONS`), Facebook's Graph API version, scopes, and fields (`FACEBOOK_PROVIDER_OPTIONS`), and never signing in by an address. A provider's three variables are in the table above. Settings refuse a provider turned on without both credentials, and one credential set without the other.
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION` are read by boto3, not settings, and only if email moves to Amazon SES (see [Email](development.md#email)).

The PWA's static site (`app` in `.do/production.yaml`) gets two variables at build time only. The frontend reads them, not Django. `.do/sites.yaml` sets no variables.

| Build variable | Purpose | Value in the spec |
| --- | --- | --- |
| `PUBLIC_API_MOCK` | Turns the frontend's mock API off in the production build. | `off` |
| `APP_COMMIT` | The deployed commit the Profile page shows (#349). | `${_self.COMMIT_HASH}` |
