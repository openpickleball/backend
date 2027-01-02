# Contributing to the OPEN backend

This guide covers the workflow for this repository. It adds to the [organization contributing guide](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md), which still applies: read it first. If you use AI tools, follow its [AI-assisted contributions](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md#ai-assisted-contributions) section, which also explains `CLAUDE.md`. Report security problems privately, as described in the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md), never in a public issue.

To set up the project and run the tests, follow the [quick start](README.md#quick-start) in the README, then [Development](docs/development.md).

## Two rules that are never negotiable

**No real player data, anywhere.** Do not put real player names, contact details, ratings, or match histories in code, fixtures, seed data, migrations, logs, issues, pull requests, or screenshots. Use made-up data. A de-identified copy of real matches is still personal data, so it does not belong there either.

**OPEN stays free.** The [mission charter](https://github.com/openpickleball/.github/blob/main/CHARTER.md) rules out subscriptions, paid tiers, advertisements, and premium features. Do not add payment flows or anything that puts part of OPEN behind a payment. Players can always export their data.

## Pick up an issue

New here? Start with an issue labeled [`good first issue`](https://github.com/openpickleball/backend/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22).

1. Skip an issue labeled `status:blocked`, or one whose "Blocked by" list still has an open issue. It cannot be finished yet.
2. Comment on the issue to say you are taking it, so two people do not do the same work. If someone already claimed it, pick another one or ask in the issue.
3. Read the issue in full. Many issues cite the backend plan's decisions as "decisions Qn" or "Fn". Those are in [issue #1](https://github.com/openpickleball/backend/issues/1): read the ones the issue names before you start.
4. Ask questions in the issue. A question early saves a rewrite later.

This repository links every pull request to an issue, so if none exists for your change, open one first. Pick the form that fits: a task for planned work, a bug report for something broken, or an epic to group related work. Each form asks for acceptance criteria, the checkable statements that say when the work is done.

## Branches and pull requests

1. Fork the repository, or, if you have write access, create a branch from an up-to-date `main`. Never commit to `main` in a fork you plan to open a pull request from.
2. Keep each pull request to one change. Split unrelated fixes into their own pull requests.
3. Link the issue in the pull request description with `Closes #N`, so it closes when the pull request merges. Use `Refs #N` or `Part of #N` when the issue stays open. The organization's pull request template starts the description for you.
4. Add or update tests and docs when behavior changes.
5. Keep the branch up to date with `main` before review.

A pull request merges only when these checks pass:

- `lint`: `ruff check` (its security rules included, see "Supply chain checks" below), `ruff format --check`, and the pre-commit hygiene hooks.
- `types`: `mypy .`.
- `test`: passes only when `test-checks` (`manage.py check`, the missing-migrations check, the API schema check, and the error code check) and all six `test-shard` jobs (each runs a sixth of the tests in parallel) pass, and the shards' combined coverage meets the coverage floor.
- `image`: the production image builds, runs as a non-root user, and holds no local settings, database, or dev tools.
- `audit`: no locked package has a known vulnerability (see "Supply chain checks" below).
- `dependency-review`: no dependency the pull request adds or updates has a license outside its list (see "Supply chain checks" below).
- `gitleaks`: the branch's history holds no secret.
- `sign-off`: every commit carries a DCO sign-off.
- `pull-request / check`: the commit messages follow "Commit messages" below, the title has no type prefix, and the description links an issue and is not damaged by shell escaping. It runs again when you edit the title or description.

`partner-contract` also runs on every pull request. It fails when the pull request breaks the partner contract without the `breaking-change-approved` label (see "API schema" below), and runs again when a label is added or removed. It is meant to be a required check but is not in the `main` ruleset today, so a maintainer checks it before merging.

`agreement-versions` runs when a pull request changes `config/settings.py` or the check itself, on every push to `main`, and every day. It fails when the default Terms of Service or Privacy Policy version in the settings is not the one openpb.org shows, or when it cannot read a page. It is not a required check, because it depends on a website. Run it yourself with `python3 scripts/check_agreement_versions.py`.

`rating-spec` runs when a pull request changes `scripts/check_rating_spec.py`, its test, or its workflow, on every push to `main`, and every day. It fails when a rating spec recorded in that script has no tag in openpickleball/rating-spec, when the tag names another commit, or when it cannot read the tags. It is not a required check, because it depends on another repository. Run it yourself with `python3 scripts/check_rating_spec.py`.

`fuzz` runs when a pull request changes a parser the fuzz targets cover, a fuzz target, `uv.lock`, or the workflow itself, and every week (see "Fuzzing" below). It is not a required check, because it tries new input each time and can find an old bug your change did not cause. If that happens, open an issue for it, or report it privately when it is a security problem.

A maintainer reviews and merges every pull request.

## Sign off every commit

Every commit needs a [Developer Certificate of Origin](https://developercertificate.org/) sign-off. Add it with `-s`:

```bash
git commit -s -m "Describe your change"
```

If the `sign-off` check fails, add the missing sign-offs and push again. For the last commit only:

```bash
git commit --amend -s --no-edit
```

For every commit on your branch, fetch the current `main` and rebase onto it. In a fork, first add this repository as a remote once: `git remote add upstream https://github.com/openpickleball/backend.git`.

```bash
git fetch upstream && git rebase --signoff upstream/main
```

For a branch in this repository, use `git fetch origin && git rebase --signoff origin/main` instead.

Both rewrite your branch, so push with `git push --force-with-lease`. Only do this on your own branch.

## Commit messages

Follow the organization's [commit message rules](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md#commit-messages): an imperative subject of at most 72 characters with a capital letter, no type prefix such as `test:`, no period at the end, then a blank line and a body that says why. The `pull-request` check runs them on every pull request, through the organization's shared workflow.

`uv run pre-commit install` also installs the organization's `commit-message` hook, which checks the same rules and the sign-off on each commit before you push. If you installed the hooks before this rule, run it again to add the hook. To reword a commit that is already pushed, use `git rebase -i`, then `git push --force-with-lease`.

When you write a pull request description or commit message from a shell, pass it from a file (`gh pr create --body-file`, `git commit -F`). In a double-quoted PowerShell string, a backtick is an escape character, so Markdown code spans are lost.

## Code style

The tools are the source of truth for style. Do not argue formatting in review: run them.

- [ruff](https://docs.astral.sh/ruff/) for lint and formatting, configured in `pyproject.toml`.
- [mypy](https://mypy.readthedocs.io/) in strict mode with django-stubs, configured in `pyproject.toml`.
- [pre-commit](https://pre-commit.com/) runs both, plus hygiene checks, on every commit. See `.pre-commit-config.yaml`.
- `.editorconfig` sets encoding and whitespace defaults for your editor: UTF-8, LF line endings, a final newline, no trailing spaces, and the indent size for Python, YAML, and TOML files. Its Python settings match ruff format.

```bash
uv run pre-commit install
uv run pre-commit run --all-files
```

The section [Lint, types, and git hooks](docs/development.md#lint-types-and-git-hooks) explains what mypy needs to run. If a rule can be checked by ruff, enable the ruff rule instead of adding it here. These conventions are the ones a tool cannot check:

- **Names come from [`CONTEXT.md`](CONTEXT.md).** Use its terms for models, endpoints, fields, tests, and docs: Player, Account, Match, Organizer, and so on. Say "player", "match", and "organizer", not "user" or "entity". If you need a new term, add it to `CONTEXT.md` in the same pull request.
- **Apps live under `apps/`.** Each first-party Django app is a package in `apps/<app>/`, with its tests in `apps/<app>/tests/` and its API operations on a `Router` in `apps/<app>/api.py`. The `config/api.py` docstring shows how to mount a router.
- **Write an ADR for decisions that are hard to reverse.** [`docs/adr/README.md`](docs/adr/README.md) says when to write one and gives the template. Check the existing records before changing a decision they cover.

## Tests

Every change to behavior needs tests that would fail without it. A bug fix needs a test that reproduces the bug.

- Write tests with [pytest](https://docs.pytest.org/): plain functions, plain `assert`, `pytest.raises`, and fixtures. Do not use `self.assert*` or `assertRaises`. Ruff's pytest-style rules (`PT`) check this.
- Build test records with the [factory_boy](https://factoryboy.readthedocs.io/) factories, such as `UserFactory` in `apps/accounts/tests/factories.py`. They fill in made-up [Faker](https://faker.readthedocs.io/) data. When you add a model, consider adding a factory for it.
- Tests run against Postgres, not SQLite. Start the [local services](docs/development.md#local-services) before you run them.
- `uv run pytest` fails when total coverage drops below `fail_under` in `pyproject.toml`. Do not lower the floor to make a pull request pass.
- The floor counts all of `apps` and `config`, so a narrow run (one file, or `-k`) usually fails it. Add `--no-cov` to those runs:

```bash
uv run pytest --no-cov apps/accounts
```

- `uv run pytest -n auto` runs the suite in parallel with pytest-xdist, one worker per CPU. Each worker gets its own test database, so tests must not depend on running in one process or in a set order.
- Autovacuum and JIT are off in the test databases. Tests roll their rows back, so autovacuum would record that a table is empty, and Postgres would then plan slow queries for a later test that adds many rows. When it comes is chance, so test times would change from run to run. Without autovacuum, Postgres would spend longer compiling long queries (JIT) than running them.
- The rating card script's browser tests run in an installed Chrome or Chromium. Without one they are skipped on your machine. CI always runs them.
- CI runs the suite as six shards, each in its own job. To run the same tests as one of them, use `uv run pytest -n auto --no-cov --shard 2/6`. A test's shard comes from its name and path, so a new test needs no setup.

## Fuzzing

[Atheris](https://github.com/google/atheris) runs OPEN's parsers on input it makes up, and keeps the input that reaches new code. The targets are in `fuzz/targets.py`: OPEN Codes (`codes`), Account emails (`email`), the CSV results format (`csv`), the partner submission format (`submission`), and webhook URLs (`url`). They need no database, cache, or network. Atheris runs on Linux with an x86_64 processor only. It is in the `fuzz` dependency group, which `uv sync` leaves out.

```bash
uv run --group fuzz python -m fuzz                        # every target at once, for 60 seconds
uv run --group fuzz python -m fuzz email url --seconds 600
```

The command fails when a target breaks a rule, raises an error it should not, takes more than 10 seconds of processor time on one input, or uses too much memory. When it fails:

1. Read the printed traceback and the value that caused it. If the problem is a security one, stop and report it privately, as the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md) describes. The log and the artifact of a failed workflow run are public, so fix a security finding from one right away, and give no more detail in public than the run already shows.
2. Run the input again with the command it prints, such as `uv run --group fuzz python -m fuzz email --replay var/fuzz/email-crash-...`. The input is saved in `var/fuzz/`, which git ignores. A failed run of the workflow keeps it as the artifact `fuzz-inputs`: download it to replay it. Replay it on the same version of the targets, because a change to how a target builds a value changes what the input means.
3. Write a regression test for the parser with the value, which is printed as Python (`--replay` prints a long one whole). Then fix the parser. If the parser is right and the target's rule is wrong, fix the rule.

The test suite runs the same targets on a few hundred random values, without Atheris, on any platform (`config/tests/test_fuzz_targets.py`). When you change what a parser accepts, change its target too. To add a target, add it to `TARGETS` and its name to `TARGET_NAMES` in `fuzz/__init__.py`, add its parser to `PARSER_MODULES` there and to the paths in `.github/workflows/fuzz.yml`, and add a test that breaks the parser and expects the target to fail.

## Migrations

- Generate migrations with `uv run python manage.py makemigrations`. Never write one by hand. Where a generated migration needs a line makemigrations cannot write, such as the `run_before` in `apps/partners/migrations/0001_initial.py` (ADR 0010), add only that line, with a comment saying why.
- Aim for one migration per app per pull request. If you change a model again before your pull request merges, delete your unmerged migration and generate it again, instead of stacking a second one on top. Before you delete it, migrate your local database back with `uv run python manage.py migrate <app> <previous migration>`, so the database keeps no record of a migration that no longer exists. If it is the app's first migration, use `zero` in place of the previous migration.
- Never edit or delete a migration that has merged to `main`. Other databases have already applied it. Change the schema with a new migration.
- CI runs `makemigrations --check --dry-run` and fails when a model change has no migration. Run it yourself before you push:

```bash
uv run python manage.py makemigrations --check --dry-run
```

## Supply chain checks

- Install only from the lock file. CI runs `uv sync --locked`, which fails when `uv.lock` is out of step with `pyproject.toml` and checks each package against its hash in `uv.lock`. The production image installs the same way. After changing dependencies, run `uv lock` and commit both files.
- The `audit` workflow (`.github/workflows/audit.yml`) runs `scripts/audit_dependencies.py` on every pull request, every push to `main`, and every Monday. Its `audit` job is a required check on `main`. It runs [pip-audit](https://pypi.org/project/pip-audit/) against every package in `uv.lock`, whatever its dependency group, platform, or Python version, and fails on any known vulnerability, or when pip-audit does not report on one of them. Run it yourself with:

```bash
uv run python scripts/audit_dependencies.py
```

- The audit also fails when a package in `uv.lock` does not come from PyPI: its source must be the PyPI index, and every sdist and wheel URL must be on PyPI's file host (`https://files.pythonhosted.org/packages/`). There is no exception: the engine is installed from PyPI too (ADR 0095), with its hashes in the lock file, and pip-audit checks it like any other package. Dependabot leaves the engine alone: upgrade it as [docs/engine.md](docs/engine.md) describes.
- Dependabot (`.github/dependabot.yml`) opens weekly pull requests for Python packages, GitHub Actions, the Dockerfile's base images, and the pre-commit hooks (including the organization's `commit-message` hook), with minor and patch updates grouped. It misses Python packages with extras (such as `django-allauth[mfa]`), so update those by hand until the upstream issue named in `.github/dependabot.yml` is fixed. It keeps the Python minor version that `.python-version` names. Secret scanning, push protection, and Dependabot alerts are turned on in the repository settings, so a push that contains a known secret pattern is refused.
- Every action in a workflow is pinned to a full commit SHA, with its version in a comment, and every workflow sets least-privilege `permissions:`. A test (`config/tests/test_supply_chain.py`) checks both. There is no exception: the release workflow signs with GitHub's own attestation action, pinned like the rest ([ADR 0120](docs/adr/0120-github-attestations-for-release-assets.md)).
- The `Secrets` workflow (`.github/workflows/secrets.yml`) runs [gitleaks](https://github.com/gitleaks/gitleaks) over the whole git history on every pull request and push to `main`, with redacted output (#103). Its `gitleaks` job is a required check on `main`. The scan uses only the default rules. Inline `gitleaks:allow` comments and a repository `.gitleaks.toml` are ignored. The scan also covers files git treats as binary (a `.gitattributes` `-diff` line or a NUL byte makes one) and the full content of a file renamed in an ordinary commit. It ignores the user's and the system's git configuration, and `git replace` (#800). It prints the entries of `.gitleaksignore`, whose findings it skips. It does not find a secret in gitleaks' default allowlisted paths (such as `node_modules/`, `venv/lib/`, lock files, and `.svg` or `.pdf` files), in a file stored as UTF-16, or in a commit message. It also misses a secret added to an allowlisted path when a merge then moves the file to another path. So reviewers check changes to `.gitleaksignore`, and any secret-looking content in those places. They also check changes to `scripts/scan_secrets.sh` and `scripts/check_scan_secrets.sh`, since the job runs them from the pull request. The scan lives in `scripts/scan_secrets.sh`, and the job first runs `scripts/check_scan_secrets.sh`, which checks it on throwaway repositories (#709). It scans merge commits with `--remerge-diff`, so a secret added while resolving a merge conflict is found. It also fails with one of these messages when it could not scan everything: "gitleaks reported an error, so the history was not fully scanned." or "gitleaks scanned no commits, so the history was not fully scanned." (rerun the job; if it fails again, check the history and the gitleaks version, or, when the log says "Killed", check for a memory or time limit that stops git), "git log did not finish, so the history was not fully scanned." (rerun the job; if it fails again, check for a memory or time limit that stops git, and for a gitleaks version that runs git differently, #923), "git could not list the merge commits, so the history was not fully scanned." or "git could not read the repository, so the history was not fully scanned." (git could not read the history, or the revision does not exist), "This is a shallow clone, so the history was not fully scanned." (fetch the whole history with `fetch-depth: 0` or `git fetch --unshallow`, then scan again), and "These commits merge more than one branch at once, so they cannot be scanned" (merge one branch at a time instead, then push again). The job turns GitHub workflow commands off while the scan prints, so a file name in a pull request cannot hide a line of the log. Dependabot cannot update its binary: to upgrade, change the version and the sha256 in the workflow together, from the release's checksums file, and check that the job's "Check the scan" step still passes. A test (`config/tests/test_secret_scan.py`) pins its shape. A finding that is not a secret (a made-up test value or a published test vector) is checked by hand, then listed by fingerprint in `.gitleaksignore` with a comment saying why. A fingerprint names a commit, so one for a pull request's own commit goes stale when that commit is rebased or squashed: add it after the final history is settled, or list the merged commit's fingerprint. A finding in a file that had a conflict in a merge commit names the file with a `b/` prefix (such as `b/config/settings.py`): copy the fingerprint as the job prints it. A real secret is rotated, never listed (see [Data store access](docs/runbooks/data-store-access.md)). Credentials in tests and CI are obviously made up.
- The `dependency-review` workflow (`.github/workflows/dependency-review.yml`) checks the license of each dependency a pull request adds or updates, with GitHub's [dependency review action](https://github.com/actions/dependency-review-action). Its `dependency-review` job is a required check on `main`. It allows only licenses whose code may be part of a work under AGPL-3.0-or-later. It covers the Python packages, dev packages included, and the actions that GitHub's dependency graph reports. It does not cover base images, pre-commit hooks, or downloaded binaries (gitleaks, oasdiff): check their licenses by hand. It does not check vulnerabilities, since the `audit` job does. A dependency with no known license is only listed in the run's summary and does not fail the check, so read the summary and check that license by hand. A license that is not a valid SPDX expression fails the check. To allow another license, add its SPDX identifier to `allow-licenses`, and say in the pull request why AGPL-3.0 code may include it. Never add a GPL, LGPL, or AGPL license below version 3, not even an `-or-later` one: the action would then allow `GPL-2.0-only` too, and it already accepts a package under `GPL-2.0-or-later`. When GitHub reports the wrong license for a package, or one that does not cover its code, read the license in the package itself, then add the package to `allow-dependencies-licenses` with a comment that says why.
- Code scanning runs [CodeQL](https://codeql.github.com/) with GitHub's default setup and its extended set of security queries. It is a repository setting, so there is no workflow file for it. Do not add one: GitHub refuses the results of a CodeQL workflow while the default setup is on. Every alert is either fixed or dismissed with a reason that says why it is not a problem. An alert that needs a larger fix stays open, with an issue that tracks it.
- Ruff's security rules (`S`) run on all first-party code in the `lint` job, except migrations, so review raw SQL in a migration by hand. Tests leave out only the rules about asserts, made-up credentials, and fixed commands. When a finding is a problem, fix it. When it is not, mark it on its own line with the reason: `# noqa: S608 - table name from the model, value is a parameter`. A test (`config/tests/test_noqa_reasons.py`) fails on a security mark with no reason, on a bare `# noqa`, on codes joined with no space or comma, and on a mark that covers a whole file.
- The Publish image workflow builds and signs the production image only for a commit that is on `main`. It checks out `main`, not a ref from the event, checks in that history that the commit is a full commit SHA on `main`, and only then checks out the commit, all before it logs in to the registry.

### When the audit or an alert reports a vulnerability

1. Upgrade the package to a fixed version (`uv lock --upgrade-package <name>`), run the tests, and open a pull request. A Dependabot security update may already have opened one.
2. If no fixed version exists, or the fix cannot land yet, and the vulnerability does not affect OPEN (the vulnerable code is never called, say), a maintainer may accept it. Add an entry to `.github/pip-audit-exceptions.toml` with the advisory id, the package, the reason, and an expiry date. The exception covers that advisory in that package only, and the audit fails once the package leaves `uv.lock`. The audit fails once that date passes, so the exception is reviewed again.
3. A vulnerability that does affect OPEN is a security problem: report it privately, as the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md) describes, not in a public issue or pull request.
4. If push protection blocks a push, remove the secret from the commits before pushing again. If a real secret was ever pushed, treat it as leaked: revoke it and tell the maintainers privately.

## OpenSSF Best Practices entry

This repository has an entry at bestpractices.dev for the OpenSSF Best Practices badge: [project 18906](https://www.bestpractices.dev/projects/18906). Its answers are public statements about the project, so each one must be true of `main` and link to its evidence.

- **Owner:** the maintainer who creates the entry owns it and keeps its answers current.
- **Review:** the owner reviews the answers when the way this project reports, fixes, scans for, or announces security problems changes, and when its release or test process changes. If your pull request changes one of these, say so in its description.
- **When an answer stops being true,** the owner changes it on the entry, even if that loses the badge, and opens an issue for the gap.

## API schema

- `openapi/openapi.json` is the API's OpenAPI document. A command generates it. Never edit it by hand. Its `servers` always names production, `https://api.openpb.org`, whatever `BACKEND_URL` you export with; the served document names `BACKEND_URL` (ADR 0129).
- The docs page's description, tags, contact, and license are in `config/api_docs.py`. A new tag needs an entry in `API_TAGS`, with a one-line description, ending with `APP_ONLY` when only the OPEN app uses it.
- Regenerate it whenever you change an operation, a schema, or the API's title, version, or description, and commit it with the change:

```bash
uv run python manage.py export_openapi_schema
```

- `info.version` is the release version, read from `pyproject.toml`. Raise it only for a release (docs/deployment.md, "Releases and deploys").
- Run the export and the check with `DJANGO_DEBUG` on, as `.env.example` sets it. With it off, the document names the session cookie `__Host-sessionid`, so the export rewrites the file and the check fails.
- CI runs `export_openapi_schema --check` and fails when the committed file differs from the API. The test suite checks it too. Run the check yourself before you push:

```bash
uv run python manage.py export_openapi_schema --check
```

- The partner contract is every operation that accepts `PartnerAuth`, with `/oauth/token/`, `/oauth/authorize/`, and `/oauth/revoke_token/`, the error codes they return, the match submission format, the webhook events, and the rating card's address, element, and attributes ([ADR 0121](docs/adr/0121-partner-api-versioning-and-deprecation.md)). The `partner-contract` check (`.github/workflows/api-contract.yml`) compares those operations in `openapi/openapi.json` with the copy at the newest release tag, using [oasdiff](https://github.com/oasdiff/oasdiff) pinned and checksummed in `scripts/install_oasdiff.sh`, and fails on a breaking change. oasdiff's errors and warnings both count, with the levels in `scripts/oasdiff-levels.txt` set to ADR 0121's list: a new response enum value passes, and a new response status fails. The check cannot see everything: webhook payloads (`apps/webhooks/tests/test_payload_contract.py` pins their fields), what an error code or a field means, those three `/oauth/` endpoints, and the rating card. If your pull request breaks one of those, say so in its description, and a maintainer adds the label by hand. A change to the rating scale or the engine's parameters moves the numbers and is not a contract change. To deprecate an operation or field, mark it `deprecated` and give it an `x-sunset` date at least 180 days out (django-ninja's `openapi_extra`); the check fails on a deprecation without one, and on a removal before its date. If a maintainer decides the change may ship, they add the `breaking-change-approved` label to the pull request and the check passes; the change then needs a changelog note and, once the promise has started (ADR 0121, "Amendment"), the deprecation notice ADR 0121 requires. Prefer deprecating in place: add the new field or operation beside the old one. Run the check yourself with oasdiff installed:

```bash
uv run python scripts/partner_contract.py check --oasdiff "$(command -v oasdiff)"
```

- Each published GitHub release carries the file as the asset `openapi.json`, the partner contract's changelog since the previous release as `changelog.md` (generated by `scripts/partner_contract.py changelog`), and their build provenance attestation's Sigstore bundle as `openapi.sigstore.json` (`release.yml`, [ADR 0120](docs/adr/0120-github-attestations-for-release-assets.md)). GitHub also keeps the attestation with the repository. The `partner-docs` repository publishes the Apache-2.0 copy of the API specification at [partner.openpb.org](https://partner.openpb.org), from the signed `openapi.json` of each release it lists.
- To check that a release's `openapi.json` or `changelog.md` was built by this repository's release workflow from the tagged commit, put the release's tag in place of `vX.Y.Z` and run either command (name `changelog.md` in place of `openapi.json` to check the changelog). Both fail on a file that differs from the one the attestation names. With the GitHub CLI, signed in:

```bash
gh attestation verify openapi.json --repo openpickleball/backend --signer-workflow openpickleball/backend/.github/workflows/release.yml --source-ref refs/tags/vX.Y.Z
```

- Or, with no GitHub login, download both assets and run [cosign](https://github.com/sigstore/cosign):

```bash
cosign verify-blob-attestation --bundle openapi.sigstore.json --type slsaprovenance1 --certificate-identity https://github.com/openpickleball/backend/.github/workflows/release.yml@refs/tags/vX.Y.Z --certificate-oidc-issuer https://token.actions.githubusercontent.com openapi.json
```

- A manual run of the Release workflow (Actions, Release, "Run workflow") is a dry run: it checks the document, writes the changelog against the newest release, attests both, then keeps the files as the run's artifacts without touching a release. Its attestation names the branch, so check it with `--source-ref refs/heads/main` (or `@refs/heads/main` at the end of cosign's `--certificate-identity`).
