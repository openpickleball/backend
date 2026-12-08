# 0111. SLSA provenance for release assets, with the generator called by tag

- Status: Replaced by [ADR 0120](0120-github-attestations-for-release-assets.md)
- Date: 2026-12-06

This answers issue #399. It adds one exception to the supply chain rule of #104 (every action pinned to a full commit SHA).

## Context

Each published GitHub release carries the reviewed OpenAPI document as the asset `openapi.json` (`.github/workflows/release.yml`). Partners will build against it (#184), so they need a way to check that the file came from this repository's workflow and the tagged commit, and was not swapped after the fact. Until now the asset had no signature or provenance.

Two standard ways were weighed. GitHub's own attestation action (`actions/attest-build-provenance`) keeps every action pinned to a SHA, but its bundle is checked with `gh attestation verify`, and a release asset named `*.sigstore.json` is a signature, not SLSA provenance. The SLSA framework's generic generator (`slsa-framework/slsa-github-generator`, `generator_generic_slsa3.yml`) signs SLSA build provenance for any file from its sha256, writes it as an `*.intoto.jsonl` asset, and is checked with `slsa-verifier`. It meets SLSA Build Level 3: the provenance is made and signed in a reusable workflow the calling repository cannot change.

That isolation has a cost. `slsa-verifier` trusts the provenance only when the signing workflow was called by an exact `vX.Y.Z` tag of the generator, and the generator fails when called by a commit SHA or a shorter tag. The generator's documentation records this, and `slsa-framework/slsa-verifier#12` tracks verifying by SHA. Scorecard's Pinned-Dependencies check exempts this one reusable workflow for the same reason.

## Decision

- **The SLSA generic generator signs the release's OpenAPI document.** `release.yml` has three jobs. `build` (read only) checks out the release's tag, runs `export_openapi_schema --check`, hashes `openapi.json` with `sha256sum`, and keeps the file as a workflow artifact. `provenance` calls the generator with that hash and writes `openapi.intoto.jsonl`. `attach` runs only after the provenance is made, checks that the downloaded file still has the hash the provenance names, and uploads it to the release. A release never gets the document without its provenance.
- **The generator is called by its exact tag.** The `provenance` job's `uses:` names `generator_generic_slsa3.yml@vX.Y.Z`, the one reference in any workflow not pinned to a commit SHA. `config/tests/test_supply_chain.py` allows exactly that reusable workflow, by a full `vX.Y.Z` tag, as the `provenance` job of `release.yml`, and nowhere else. Dependabot updates the tag with the other actions.
- **Write access per job.** Top-level permissions stay `contents: read`. The `provenance` job alone gets `id-token: write` (to sign through Sigstore), with `actions: read` and `contents: write`, which the generator's own jobs ask for and GitHub requires the caller to grant even when the upload is skipped. The `attach` job gets `contents: write` to upload the document. The `build` job holds no write token and restores no cache.
- **A dry run.** The workflow also runs by hand (`workflow_dispatch`), from main. A manual run checks, hashes, and signs exactly as a release does, but keeps the document and its provenance as workflow artifacts and uploads nothing to a release (`upload-assets` is true only for the `release` event). The generator does not support `pull_request`, so there is no pull request path; `config/tests/test_deploy_workflows.py` pins the workflow's shape and runs its hash and check scripts against the committed document.
- **How a partner checks it.** `slsa-verifier verify-artifact openapi.json --provenance-path openapi.intoto.jsonl --source-uri github.com/openpickleball/backend --source-tag vX.Y.Z`, with the release's tag (CONTRIBUTING.md, "API schema").

## Consequences

- Every release from the first carries `openapi.json` and `openapi.intoto.jsonl`. Scorecard's Signed-Releases check looks for an `*.intoto.jsonl` asset on each of the recent releases, and gives its top score when every one has it.
- A release runs the `release.yml` of its own tag. A tag on a commit from before this change runs the old workflow, which attaches no provenance, so only tags on a commit that includes this change get it.
- The provenance is recorded in the public Rekor transparency log, with the repository's name. The repository is public, so this reveals nothing new.
- A tag can be moved, unlike a SHA. The trust rests on the SLSA framework's release process for its tags and on `slsa-verifier` checking the signing workflow's identity, not on the pin. A generator upgrade is reviewed like any action update.
- If the generator fails, the release run fails and the document is not attached; rerun the workflow once the cause is fixed. A failed release run never leaves a document without provenance.
- The container image is not covered: Publish image attaches its own build provenance attestation (#63), and App Platform deploys by digest.
