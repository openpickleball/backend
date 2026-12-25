# 0095. Install the engine from PyPI

- Status: Proposed
- Amended by: [ADR 0099](0099-self-reported-matches-count-toward-reliability-at-launch.md) (the pin stays at 1.0.0 only until the pilot ends or engine 1.1.0 is adopted; then it moves to the release with the reliability cap, followed by the recompute); [ADR 0161](0161-adopt-engine-1-1-0.md) (the pin moves to 1.1.0)
- Date: 2026-12-05

This answers issue #480. It replaces the git pin of decision Q4 in issue #1, also stated in [ADR 0001](0001-django.md)'s engine bullet. The rest of Q4 stands: the engine is a demonstration package, and its output stays labeled as demonstration ratings.

## Context

Decision Q4 pinned the engine as a git dependency on a release tag (`openpickleball-engine @ git+https://github.com/openpickleball/engine@v1.0.0`). That had costs:

- `uv.lock` held the tag and its commit but no artifact hash.
- pip-audit could not check the engine, so the dependency audit carried a git exception for it alone.
- Every place that ran `uv sync` needed git: the production image's build stage installed it, and the compose services used the larger uv image.

The engine now publishes each release to PyPI as `openpickleball-engine`, from its own release workflow with PyPI trusted publishing. Each artifact carries a publish attestation that names the workflow, the tag, and the commit. Version 1.0.0 is there. The maintainer decided on 2026-12-05 that the backend uses the PyPI release.

Before the switch, the 1.0.0 artifacts were checked against the `v1.0.0` tag (commit `be2a0ff59065f7273b5dc13e395e5ec25ee01d3c`):

- Both PyPI attestations (wheel and sdist) verify against `github.com/openpickleball/engine` (`pypi-attestations verify pypi`). Their signing certificates name the `release.yml` workflow at `refs/tags/v1.0.0` and source commit `be2a0ff`.
- The wheel's `open_engine/` is byte for byte the tag's `src/open_engine/`, and every file in the sdist other than the generated `PKG-INFO` is byte for byte the tag's file.
- The hashes uv locked are the ones PyPI lists and the attestations sign.

## Decision

- The backend depends on `openpickleball-engine==1.0.0`: one exact version, from the default PyPI index. Never from a git tag, and never from TestPyPI or another index.
- `uv.lock` holds the engine's PyPI source and its artifact hashes, like every other package.
- The dependency audit has no exception: every package in `uv.lock`, the engine included, must come from `https://pypi.org/simple`, and pip-audit checks the engine too. A git, URL, path, or other registry source fails the audit. So does a file URL off PyPI's file host (`https://files.pythonhosted.org/packages/`): uv downloads each file from the URL the lock gives it, whatever the source says.
- Dependabot still leaves the engine alone. An upgrade is a deliberate change (`docs/engine.md`): verify the new release's attestations against its tag, bump the exact pin with uv, check the locked hashes against PyPI's, run the backtest, and recompute after the deploy.
- Nothing installs git to fetch the engine: the image's build stage installs no git, and the compose services use the slim uv image.

## Consequences

- The lock file pins the engine by hash, so `uv sync` refuses a changed artifact, and vulnerability databases can report against the engine by name.
- The audit is stricter: one rule for every package, and no pattern for a git URL to keep current.
- The backend now trusts PyPI, and the engine's release workflow, for the engine as it does for every other dependency. A release that does not match its tag would pass `uv sync`. The upgrade procedure's attestation check covers that, by hand, at each upgrade.
- Builds no longer need git or network access to GitHub to install dependencies.

## Alternatives considered

- **Keep the git pin.** It needs git everywhere and leaves the engine out of pip-audit and out of hash checking.
- **TestPyPI.** It is for trying a release, not for depending on it: anyone can claim a name there, and its files can be removed.
- **A range (`>=1.0,<2`).** A new engine release can change ratings and needs a recompute, so it must never arrive through a lock refresh.
