# 0114. Where the partner sandbox runs

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: the seeded player aged 15 is shared like an adult, and no seeded adult has private stored rating sharing; `found: false` comes from an unlinked platform player ID)
- Amended by: [ADR 0138](0138-webhook-test-events-in-the-sandbox.md) (#88: the sandbox runs beat, sends webhook test events, and may reach the partner's own machine)

This answers the decision issue #74 asks for, and records the owner's decisions of 2026-12-06 in that issue: the sandbox runs locally for now, and a hosted sandbox is the planned upgrade.

This amends [ADR 0064](0064-organizer-and-application-vetting.md) (the sandbox check gate is deferred until the sandbox is hosted), [ADR 0010](0010-partner-application-model.md) (what `is_sandbox` means in production), [ADR 0067](0067-partner-bearer-authentication.md) (it left the token endpoint's sandbox rules to #74), and [ADR 0012](0012-match-submission-permissions.md) (match permissions now check sandbox status, see Implementation).

Amended in place on 2026-12-29, by the owner's decision on #711: production's database is not recreated ([ADR 0152](0152-pilot-reset-recreates-the-database.md), superseded). This record said that it would be, to remove made-up matches from #62. Production held 0 matches on 2026-12-29. The argument that rests on the append-only Ledger is unchanged.

## Context

Partners need to test an integration against made-up data without touching anything real. The plan put the sandbox in staging, but there is no staging environment: OPEN runs local development and production only (decision of 2026-11-25 in #1). So where the sandbox runs had to be decided first.

Much already depends on the sandbox:

- Registration (#29, #430) creates every application unapproved, with `is_sandbox` true, and production access comes only after a moderator's review.
- ADR 0064 makes a scripted sandbox check a condition of production approval: the application submits matches, handles a 409 duplicate and a 429 throttle answer, and refreshes its token. A pass makes it eligible. It never approves it. #29 shipped approval without this rule and left it to #74.
- Webhook test events (#88) are for sandbox applications only.
- The quick start (#97), request collection (#522), and example integration (#524) promise a working integration against sandbox credentials and sandbox players, the quick start in about 15 minutes.

What exists today:

- `PartnerApplication.is_sandbox` is true by default, and approval sets it to false. The token endpoint refuses any application that is not approved (`validate_grant_type` in `apps/partners/oauth.py`), so a sandbox application gets no token in production.
- The Ledger is append-only (hard rule 3), and nothing deletes a counted Match. So a made-up Match that counted in production would stay there for good. Production held no matches on 2026-12-29 (#711).
- `seed_dev_data` runs only with DEBUG on. factory_boy and Faker are development dependencies, and CI checks that the production image holds no development package.
- Production costs $45.15 a month at the smallest sizes (#61, docs/deployment.md "Monthly cost").

Every option had to meet one rule, called the isolation rule below: **a sandbox application never reaches production data or gets production grants.** Production data is every Account, Player, Match, rating, Audit Event, and Partner Application in production. Production grants are approval, a Scope Set, and an Organizer Application Grant in production. This is a security-sensitive boundary (hard rule 8): a sandbox token that reaches production data could read real players or move real ratings.

## Options

### (a) In production, isolated by a flag

Sandbox applications, Players, and Matches live in the production database, marked as sandbox rows, filtered out of everything else.

- **Isolation rule.** Enforced in code, by a filter on every query that can return a Player, Match, rating, statistic, or notice: partner reads, the rating lookup and its cache (ADR 0108), rankings and percentiles (ADR 0109), replays and `recompute_ratings`, exports, notifications, the MCP server, and the rating card. One missed filter leaks. The line between a sandbox token and a production one is a single boolean on the application row.
- **Hard rule 3 and reset.** Sandbox Matches would be Ledger rows. A reset needs a written exception to hard rule 3 and a delete path production never had. Otherwise sandbox data only grows, in the same tables, backups, and restore drills as real data.
- **Hard rule 8.** Replays, confirmation, duplicate detection, and the trial (ADR 0064) all have to learn that sandbox Matches exist and never touch a real Player.
- **Other risks.** Seeded players need Accounts (ADR 0002), and their notices would send email to made-up addresses from `mail.openpb.org`. Seeding would need factory_boy in the production image, or a second seeding path.
- **Quick start and ADR 0064 check.** Both possible.
- **Cost.** Nothing extra.

### (b) Locally, with Docker Compose

The partner runs the published backend image on their own machine with Postgres, Valkey, and a worker, and a setup command seeds it.

- **Isolation rule.** Holds by construction: the partner's backend has its own database and keys, production never sees its tokens, and a sandbox token sent to production is unknown there and gets the same 401 `invalid_token` as any bad token (ADR 0067). The setup command refuses to run outside a sandbox, so it cannot seed production.
- **Hard rule 3 and reset.** `docker compose down -v`, then up again. Nothing in production changes.
- **Hard rule 8.** No new code path in production.
- **Quick start.** Possible if the Compose file needs no clone and no uv, and pulls the published image. Docker is still a bar that a hosted sandbox does not set.
- **ADR 0064 check.** Not provable. The partner holds the whole stack and any signing key, so nothing a local run reports can be trusted by production.
- **Cost.** Nothing.

### (c) A separate hosted sandbox app

A second App Platform app runs the backend with its own database, Valkey, secrets, and hostname.

- **Isolation rule.** Holds by construction, as in (b): no database, user, Valkey, bucket, or secret in common with production, and tokens hashed in separate databases. The one new risk is the code that issues sandbox tokens without a moderator: if it ships in the production image behind a setting, setting it on production by mistake would hand out tokens with no review. It needs a guard (see Planned upgrade).
- **Hard rule 3 and reset.** The sandbox runs the same append-only code. A reset is a scheduled wipe of the sandbox database, never a delete in production.
- **Hard rule 8.** One new rule in production: approval verifies the sandbox's signed check result.
- **Quick start and ADR 0064 check.** Both possible.
- **Privacy.** The sandbox holds real personal data of partner developers (login addresses, MFA secrets) in a second place, under ADR 0009's rules.
- **Cost.** About $30 to $45 a month (#61), depending on sizes.

### (d) A second database inside the production app

A database router sends each request and task to a second database, `open_sandbox`, when the token's application is a sandbox application.

- **Isolation rule.** Enforced in code, by the router. The production process holds credentials to both databases, and a task, signal, cache key, or transaction that forgets the alias uses the wrong one. Valkey is shared, so the cache, throttles, and Celery would need sandbox prefixes.
- **Hard rule 3 and reset.** Better than (a): a reset drops only the sandbox database.
- **Hard rule 8.** The router becomes security-sensitive code every future feature must respect.
- **Cost.** Little or nothing.

### (e) A mock server built from the OpenAPI document

A generic mock answers each documented operation with an example response.

- **Isolation rule.** Holds: it has no data.
- **Quick start.** Partly: no duplicate 409, no throttle 429, no token refresh, no webhooks.
- **ADR 0064 check.** Not possible: it checks nothing.
- **Cost.** Nothing.

### Summary

| | (a) production, flag | (b) local | (c) hosted app | (d) second database | (e) mock |
| --- | --- | --- | --- | --- | --- |
| Isolation rule enforced by | a filter on every query | the partner's own machine | a separate app, data stores, and secrets | a database router | no data |
| Ledger reset | needs an exception to hard rule 3, or never | drop the volumes | wipe the sandbox database | drop the sandbox database | none |
| New code path in production | many | none | one approval rule | many | none |
| Quick start | yes | yes, with Docker | yes | yes | partly |
| ADR 0064 check provable | yes | no | yes | yes | no |
| Extra cost a month | none | none | about $30 to $45 | little | none |

## Decision

**Local only, for now: option (b).** The sandbox is the backend run on the partner's own machine with Docker Compose. The hosted sandbox, option (c), is the planned upgrade.

- (a) is rejected as too risky under hard rules 3 and 8: isolation would depend on every read path, and a reset would need an exception to the append-only Ledger.
- (c) is rejected on cost until OPEN has more funding.
- (d) shares (a)'s weakness in another place: isolation rests on code every feature must get right.
- (e) checks nothing, so it cannot stand in for a sandbox. It may still help the partner docs later.

### The local sandbox

- **Compose file.** A partner-facing Compose file that needs no clone and no uv. It pulls the published image (`ghcr.io/openpickleball/backend`, which must be public), starts Postgres, Valkey, the web app, and a worker, runs migrations, and runs the setup command. The target is under 15 minutes from nothing to a first token on a normal laptop (#97).
- **Setup command.** One command (for example `manage.py sandbox_setup`) seeds a fixed set of made-up data, the same for every partner, and prints the credentials and the OPEN Codes the docs examples use. It cannot use factory_boy, since the production image holds no development package: it seeds with plain model code, or a separate sandbox image is built.
- **Seeded data.** Enough for the whole partner flow: a verified Organizer that owns or granted the application, an Event, made-up adult Players with confirmed platform player links (#82), a player under 18 and one whose ratings are not shared (to show the 404 and `found: false`), and existing matches, one disputed and one voided.
- **Approval.** The setup command creates an Account and an application that is already approved with every scope. No moderator.
- **Refusal outside a sandbox.** The setup command refuses to run unless the deployment is a sandbox: DEBUG on, as `seed_dev_data` requires, or a dedicated setting production never sets. A test pins the refusal. This is what keeps sandbox data out of production.
- **Same behavior as production.** The same throttles (with a documented way to lower the limits so a 429 is easy to trigger), token lifetimes, error codes (#520), and idempotency. A dedicated setting does this better than DEBUG, which changes other behavior.
- **Reset.** One command wipes the sandbox and reseeds the same fixed set of made-up data, so every partner starts from the same data: `docker compose down -v`, then up again, documented as one line.
- **Local check.** A command (for example `manage.py sandbox_check --client-id ...`) reads what the application did in the sandbox and reports whether it submitted matches, handled a 409 and a 429, and refreshed its token. The report is advisory.
- **Docs page.** One page on the partner docs site (#184): run the sandbox, get credentials, reset it, and run the check. A developer with Docker and no OPEN checkout gets a working token by following only that page.
- **Webhooks.** Test events (#88) must reach a receiver on the partner's machine. #88 decides how the outbound HTTP guard (ADR 0065) allows that in the sandbox only.

### The sandbox check gate (amends ADR 0064)

The gate is deferred until the sandbox is hosted. A local run cannot prove anything to production, because the partner holds the whole stack and any signing key. Until a hosted sandbox exists, the owner may attach the local check's report to the production access request. Moderators treat it as advisory, and approval does not depend on it. `_approval_problem` gains no sandbox rule now.

### `is_sandbox` in production (amends ADR 0010)

Production keeps `is_sandbox` as "never approved for production". It is true from registration until approval completes and sets it to false (for a platform, the second moderator's approval, not the first). No production application with `is_sandbox` true gets a token. Sandbox credentials come only from a sandbox deployment. In a sandbox deployment, what marks an application as a sandbox application is the deployment itself, not the row's flag: the setup command's application is approved, as production's would be. So "sandbox applications only" (#88) means "only in a sandbox deployment".

### Planned upgrade: a hosted sandbox

When funding allows, the sandbox moves to a separate App Platform app, option (c), with these decisions carried over:

- **Reset** becomes a weekly scheduled wipe that keeps partner applications and their credentials.
- **Approval:** any Account with a verified email gets a sandbox application with every scope at once, visible and revocable in the sandbox admin.
- **The gate:** the sandbox issues a signed, short-lived check result tied to the owner's email, and production verifies it on the production access request. Then the ADR 0064 rule applies again, as one more rule in `_approval_problem`.

Questions to settle when it is built, because they touch the isolation rule:

- The code that issues tokens without a moderator must never be active in production. Either it ships only in a separate sandbox image, or settings refuse the sandbox setting when anything shows a production deployment.
- Who holds the signing key: only the sandbox signs, and production holds only what it needs to verify.
- Whether sandbox signup asks for the player details ADR 0094 keeps in a `SignupHold`. Sandbox Accounts only own applications, so it should not. Open signup also needs the throttles and email limits production has.
- The sandbox's own database, Valkey, users, and secrets, with nothing shared with production.

## Implementation (#74)

The rule "no production application with `is_sandbox` true gets a token" is enforced in code, not only by approval clearing the flag:

- A setting, `OPEN_SANDBOX`, marks a sandbox deployment. Settings refuse it with DEBUG off, so a production deployment can never be one. `sandbox_setup` and `sandbox_check` refuse to run unless it and DEBUG are both on.
- `PartnerApplication.is_approved` is false for an application with `is_sandbox` true unless `OPEN_SANDBOX` is on. Every token and bearer check reads it, and `apps.matches.permissions` applies the same rule from the database, so such an application gets no token and submits or changes no Match in production, even with `approved_at` set.
- The setup command's application keeps `is_sandbox` true. In a sandbox deployment the flag is ignored, as the Decision says (the deployment marks it). If its row ever reached production, it would still get no token.
- A row approved before #29 that still has `is_sandbox` true loses token access. That is this ADR's rule; no migration flips it, and approval is not changed for it. Re-approving it with the same Scope Set changes nothing, and the admin shows `is_sandbox` read-only, so such a row needs a moderator's manual fix in the database (a wider Scope Set also clears the flag, at its final approval, after a production access request).

## Consequences

- Production gets no new sandbox feature now. The isolation rule rests on the setup command's refusal, on separate deployments, and on the checks in code above (Implementation).
- Partners need Docker to try OPEN. The quick start (#97), request collection (#522), and example integration (#524) target `localhost` and the fixed seeded data.
- Account linking (#75) and the rating card (#121) need the player app's sign-in page and an embedding origin to work against a local backend. Their guides must say how, or leave those steps to production after approval. Account linking works in the sandbox since #597: the seeded application is approved for Log in with OPEN with the https redirect URI `https://localhost:8443/callback`, the seeded players sign in with a published password, and the partner runs the OPEN app locally (`pnpm dev` on `http://localhost:5173`) for the sign-in and consent pages (`docs/partners/sandbox.md`, "Log in with OPEN"). The rating card works in the sandbox since #121: its script loads from `http://localhost:8000`, on a page the partner serves from the same machine (`docs/partners/sandbox.md`, "Show a rating card").
- Production approval relies on moderators' review alone until the sandbox is hosted. The local report helps them but proves nothing.
- `ghcr.io/openpickleball/backend` must be public, so anyone can pull it.
- The hosted sandbox costs about $30 to $45 a month when it comes.

## Alternatives considered

- **(a) In production, isolated by a flag.** Rejected: too risky under hard rules 3 and 8.
- **(c) A hosted sandbox now.** Rejected on cost for now. It is the planned upgrade.
- **(d) A second database inside the production app.** Rejected: the database router would be security-sensitive code every feature must respect, and the production process would hold both databases' credentials.
- **(e) A mock server.** Rejected as the sandbox: it checks nothing.
- **Keep the ADR 0064 gate with a local check.** Rejected: a partner who holds the stack can fake any result.
