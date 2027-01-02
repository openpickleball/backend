# 0142. Generated Python and TypeScript clients for partners

- Status: Accepted
- Date: 2026-12-19
- Updated: 2026-12-19 (accepted by the owner; nothing below is built yet)
- Updated: 2026-12-29 (openpickleball/clients#13: a maintainer starts the client release by hand with each backend release, and the daily run is the backup. The client run is approved once the deploy is live. The steps are in docs/deployment.md, "Releases and deploys")
- Updated: 2026-12-30 (#914: from v0.4.0, the document's `info.version` is the same number as the tag)

This answers the decision part of issue #523. It builds on [ADR 0005](0005-api-versioning-and-error-format.md) (one error shape, stable operation IDs), [ADR 0121](0121-partner-api-versioning-and-deprecation.md) (the partner contract), [ADR 0120](0120-github-attestations-for-release-assets.md) (the signed release document), and [ADR 0095](0095-install-the-engine-from-pypi.md) (how the engine is published).

## Context

Every platform that integrates with OPEN writes its own HTTP client, token handling, and error types. Published clients would remove that work.

The maintainer decided these points on #523 on 2026-12-13. This record takes them as given:

- Python and TypeScript come first.
- The clients are generated from the released OpenAPI document, with a thin hand-written layer for token refresh, `Retry-After`, and typed errors by `code`.
- One new Apache-2.0 repository holds every language, separate from this one and from `partner-docs`.

This record settles the rest: the generators, the names, who may publish, how a backend release starts a client release, and the version numbers.

### What we tried

On 2026-12-18 and 2026-12-19 each generator ran on this repository's `openapi/openapi.json` (OpenAPI 3.1), cut down to the 24 partner operations. The token endpoint is not in that document, so the trial added a small hand-made description of it. The output was thrown away. The thin layers were throwaway code too, run against a fake server in memory, not the sandbox.

| Generator | Result |
| --- | --- |
| openapi-python-client 0.30.0 (Python) | 93 files, one module per operation, named by its operation ID, with sync and async calls. No `mypy --strict` errors. Needs `httpx2` and `attrs`. Returns an error as a value, so a rating call returns `ErrorResponse`, `PlayerRatingsOut`, or `None`. Raises `ValueError` on an enum value it does not know. |
| OpenAPI Generator 7.28.0, `python` | 62 files, without its tests. Calls are named by operation ID and errors are raised. Needs `urllib3`, `pydantic`, `python-dateutil`, and `typing-extensions`, and Java to run. Warns that its OpenAPI 3.1 support is in beta. **Its rating model refuses a valid rating**: it reads `demonstration: true` as the text `'true'`. Over 200 `mypy --strict` errors. |
| openapi-typescript 7.13.0 with openapi-fetch 0.17.0 (TypeScript) | One file of types and no generated code that runs. Every path, parameter, response, and the `Retry-After` header is typed. Calls are by path, not by operation ID. openapi-fetch is the one runtime package (a 17 kB module, plus a package of types). |
| @hey-api/openapi-ts 0.99.0 (TypeScript) | One function per operation ID, and no runtime package to install. It ships about 1,900 lines of its own runtime code inside our package. |
| OpenAPI Generator 7.28.0, `typescript-fetch` | 58 files, one class per tag, with its own runtime. The same 3.1 warning. |

Two problems in the Python output shaped the decision:

- **A new enum value breaks it.** ADR 0121 allows a new response enum value at any time and tells partners to tolerate it. The plain output raises an error on one.
- **An error comes back as a value.** Every call would need a check before its result can be used.

Both can be fixed without editing the output by hand. We prepared the document first: the error responses removed, and each response enum also allowed to be any value of its own type (text or a number). Python then returned an unknown value as it is and kept an unknown field, and the TypeScript types allowed one too. A small change to two of the Python generator's templates then made each call return only its success type, still with no strict typing errors.

With a thin layer on top, both languages got a token, asked for a new one after a 401 and sent again once, waited for `Retry-After` once, and raised an error with the stable `code`.

## Decision

### Generators

- **Python: openapi-python-client**, with a changed copy of two of its templates kept in the client repository.
- **TypeScript: openapi-typescript for the types and openapi-fetch for the calls.** The player app already uses this pair, at these versions.
- **One preparation step for both.** It reads the released document, keeps only the operations whose `security` names `PartnerAuth`, removes the error responses (the thin layer handles every error), and lets a response enum or fixed value be any value of its own type. (The document fixes `demonstration` to `true` today, which would be wrong in an installed client the day ratings become official.) It fails if an operation has no operation ID, or if an error response uses another shape than `ErrorResponse`. Account operations never reach a generator.
- Generators are pinned to one exact version, and an upgrade is a reviewed pull request that shows the difference in the output.
- Generated code is not committed. CI and the release build it from the released document, and the release keeps the built packages as files.

### The thin layer

It is written by hand, small, and does the same in both languages. It follows the [integration guide](https://partner.openpb.org/guides/integration/):

- **Tokens.** It asks `/oauth/token/` for a client credentials token with the scopes the platform names, reuses it, and gets a new one shortly before it expires. After a 401 it gets one new token and sends once more.
- **Log in with OPEN.** The platform may pass a player's access token instead. The client never refreshes that one: refresh tokens rotate, and using an old one again ends the player's sign-in (ADR 0115), so the platform that stores them must refresh them.
- **429.** It waits the `Retry-After` seconds once, up to a limit the platform can set. A second 429 is an error.
- **Nothing else is sent again.** After a timeout the platform decides, since a correction or a void is not repeatable.
- **Errors.** Any other refusal raises one error type with `status`, `code`, `message`, and `errors`, and a subtype for 429. An unknown `code` is kept as text. An answer with no error body still raises, with no `code`. The token endpoint's OAuth errors use the same type.
- **Secrets.** It never logs a token or a client secret. Both clients are for servers: the client secret must never be in a browser or a mobile app.

### Names

| What | Name |
| --- | --- |
| GitHub repository | `openpickleball/clients` |
| PyPI package | `openpickleball-client`, imported as `openpickleball_client` |
| npm package | `@openpickleball/client` |

The Python name follows `openpickleball-engine`. On 2026-12-18 a read-only lookup found no package with either name. **A free name can still be taken until we publish to it.** On npm, owning the `openpickleball` organization protects every `@openpickleball/` name.

### Who may publish

- **Only the client repository's `release.yml`, from `main`.** Both registries accept it through trusted publishing, so no publishing token is stored anywhere. Both registries then publish signed provenance for the package, the same kind of proof ADR 0120 gives the document.
- **A person approves each release, once.** One job publishes to both registries. Its `release` environment needs an approval from a reviewer the owner names, as the engine's `pypi` environment does. The job runs no project code: it downloads the built files, checks their hash, and uploads them.
- **Nobody publishes from their own computer.** The one exception is npm's first, empty version: npm has no way to set up trusted publishing for a package that does not exist.
- The registries do not enforce that last rule. An owner of either package could still upload by hand, so those accounts are the remaining risk. Both need two-factor authentication, and a version with no provenance is a sign that something is wrong.

### How a backend release starts a client release

**The client repository looks for a new backend release once a day.** The same workflow can be started by hand, for a release that should not wait, or as a dry run that stops before publishing.

1. It takes the newest backend release, and stops if that version already has a client release. It never goes back to an older one.
2. It downloads `openapi.json` and `openapi.sigstore.json`, and checks the attestation against this repository's `release.yml` at that tag, as ADR 0120 describes. A missing file or a failed check stops the run, and nothing is published.
3. It prepares the document, generates, and builds both packages.
4. It tests the built packages against the sandbox at that release: the token, one read, one submit, and the error statuses.
5. After approval it checks that no newer client version is out, then publishes to PyPI and npm.
6. When both have it, it creates the tag and GitHub release in the client repository. That release marks the version as done.

Only one run waits for approval at a time. Another run for the same release does nothing, and a run for a newer release cancels the waiting one. After a rejection, the next daily run asks again.

If only one registry got the version, a maintainer reruns the failed job in the same run. It uses the same built files and skips those a registry already has. This has to happen within 14 days: after that PyPI takes no more files for a version. The built files are kept for at least 30 days, as long as GitHub allows a rerun. A new run never finishes a half-published version, since its files could differ: it stops and says so.

A backend release is passed over if its document was never signed (as happened to `v0.1.1`), or if a newer one comes out before its run passes and is approved. The next release then goes out as usual. So one bad release never blocks the ones after it, and npm never gets an older version after a newer one, which it refuses to mark as the latest.

Approving is the only manual step in a normal release. Nothing in this repository changes: its release job gets no access to the client repository.

### Versions

- **A client has the same version as the backend release it was built from.** Backend `v0.2.0` gives `0.2.0` on PyPI and npm. The number comes from the tag. From `v0.4.0`, the document's own `info.version` is the same number (#914, ADR 0121). Every earlier document says `0.1.0`.
- A backend release gets a client release even when the partner contract did not change. The numbers may skip a release that was passed over. That is narrower than the issue's "each backend release publishes matching client versions".
- **A fix to the client alone goes out with the next backend release.** An urgent one needs a backend patch release, which also starts a production deploy. A bad version is yanked on PyPI and deprecated on npm. A published version is never replaced.
- The version says which API release a client matches. What may break is ADR 0121's promise, not the number. The thin layer's own public names follow the same rule: six months' notice once the promise has started (ADR 0121).

**One conflict, settled with this record.** The organization's [contributing guide](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md#releases-and-versioning) says the backend uses calendar versions such as `2026.12.0`, but its releases are `v0.1.0` to `v0.1.3`. The rule above works with either, as long as a month has no leading zero (npm refuses `2027.01.0`). But once a client is published as `2026.12.0`, a later `0.2.0` or `1.0.0` would look older to both registries, so the scheme has to be final first. The owner settled it by approving this record: the backend keeps `vX.Y.Z`, as released today, and the guide is to be corrected.

## Consequences

- A platform installs one package and gets typed calls, tokens, waiting, and errors by `code`.
- The preparation step and the two changed templates are ours to maintain. A generator upgrade has to be checked against them.
- **`httpx2` is new.** openapi-python-client moved to it from `httpx` in 0.30.0 (2026-11-07). It is maintained by the Pydantic organization and was first published in May 2026. It installs beside `httpx` without a conflict. If it does badly, we can move to another generator behind the same thin layer, but that changes the calls partners make.
- **The TypeScript generator is quiet.** Its last release, and openapi-fetch's, was on 2026-02-11, and it asks for TypeScript 5 to generate. Its types passed the TypeScript 6 compiler. Since it only writes types, replacing it would not change how the client behaves.
- TypeScript calls name the path (`client.GET("/api/v1/partner/players/{code}/ratings", ...)`), not the operation ID. The paths are the ones in the partner docs.
- GitHub turns off a scheduled workflow in a public repository after 60 days with no activity there. Someone then has to turn it back on. The manual start still lets a maintainer release once it is back on.
- A client can be up to a day behind its backend release, plus the time to approve.
- `scripts/partner_contract.py` is AGPL, so its filter cannot be copied into the Apache-2.0 repository without the copyright holders' agreement. The client repository writes its own.
- The Python package contains code from openapi-python-client's MIT templates, so it ships that license notice.

Still open on #523 after this record: the owner's setup steps, the release job, the operation filter, the sandbox tests, and the partner docs page.

### What only the owner can do

The steps are in [Set up publishing for the partner clients](../runbooks/partner-client-publishing-setup.md): create the repository, the npm organization, and the two trusted publishers. They need a GitHub owner, a PyPI account, and an npm account. None of them costs money.

## Alternatives considered

**Generators**

- **OpenAPI Generator for both languages.** One tool, and later more languages. But its Python client refused a valid rating, its 3.1 support is in beta, and it needs Java. It can be looked at again for a language with no better choice.
- **@hey-api/openapi-ts.** Its function names come from operation IDs, which reads better. But it ships its own runtime code, so a generator upgrade can change how our client behaves, and the player app would use a different tool. It is the first fallback if openapi-typescript stops being maintained.
- **Stay on openapi-python-client 0.29.1 with `httpx`.** It only accepts `httpx` below 0.29, and 0.29.0 is already out. We would start on a version that gets no updates.
- **Only generate Python models, and write the calls by hand.** Each new operation would then need a hand edit, which the issue rules out.
- **Ship the generators' output unchanged.** Python would break on a new enum value, and every call would need a check for an error value.

**Names**

- **`openpickleball` on PyPI and npm.** Shorter, but it reads as the whole project, and the engine is already `openpickleball-engine`.
- **`openpickleball-sdk` or `-partner`.** "Client" says what it is, and leaves room for an app that is not a partner.
- **`openpickleball-client` on npm, with no organization.** It would not protect related names.

**Who may publish**

- **A separate environment and approval for each registry.** One could be approved without the other, which leaves a half-published version.
- **npm's staged publishing**, where the workflow only submits and a person approves on npm with two-factor. It is stricter, since a takeover of the GitHub repository could not publish. But each approver needs an npm account with rights to the package, and the two languages would be approved in two places. We can turn it on later without changing the package.
- **Publishing tokens stored in GitHub.** They can leak and they need rotating.
- **TestPyPI first, as the engine does.** npm has nothing like it, and it adds a second approval. Testing the built packages against the sandbox covers more.

**Starting a release**

- **The backend's release job calls the client repository.** Immediate, but it needs a token or a GitHub App with write access to the client repository, stored in this one. This release workflow uses no stored secret today.
- **Only by hand.** Someone forgets, and the versions drift.
- **Publish the clients from this repository.** The maintainer already chose a separate one.

**Versions**

- **Separate semantic versions for the clients.** The number would say what changed in the client, and a client fix could go out alone. But platforms would need a table to find the API release, and someone would choose each number by hand.
- **A fourth number or a suffix for a client-only fix** (`0.2.0.post1`). npm has no version that means "after 0.2.0 but before 0.2.1".
