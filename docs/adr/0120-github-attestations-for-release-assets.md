# 0120. GitHub attestations for release assets

- Status: Accepted
- Date: 2026-12-07

This replaces [ADR 0111](0111-slsa-provenance-for-release-assets.md) and follows up issue #399. It removes the one exception ADR 0111 added to the supply chain rule of #104 (every action pinned to a full commit SHA).

## Context

ADR 0111 signed each release's `openapi.json` with the SLSA framework's generic generator, called by its exact `vX.Y.Z` tag. The first release with it, `v0.1.1`, failed before any job ran. The organization's Actions policy allows only listed actions and requires every action to be pinned to a full commit SHA. The generator's reusable workflow may be called by tag, but inside it the generator calls its own actions by tag (`slsa-framework/slsa-github-generator/.github/actions/...@v2.1.0`) and `softprops/action-gh-release` by a SHA the policy does not list. GitHub refuses the whole run.

A workflow dependency lockfile does not help: it covers the actions in this repository's own workflows, not the actions inside a reusable workflow another repository owns. The two ways out were to relax the organization's SHA pinning policy, which guards every repository, or to sign with GitHub's own attestation action, which Publish image already uses (#63). The owner chose the second on 2026-12-07.

## Decision

- **GitHub's attestation action signs the release's OpenAPI document.** `release.yml` has three jobs. `build` (read only) checks out the release's tag, runs `export_openapi_schema --check`, hashes `openapi.json` with `sha256sum`, and keeps the file as a workflow artifact. `attest` downloads that file, checks its hash, and signs a build provenance attestation for it with `actions/attest-build-provenance`, pinned by SHA. GitHub stores the attestation with the repository, and the job keeps the document and the attestation's Sigstore bundle, `openapi.sigstore.json`, as a workflow artifact. `attach` runs only for a release, checks the hash again, and uploads both files to the release. A release never gets the document without its attestation.
- **The signing job runs no project code.** Only `attest` holds `id-token: write` (with `attestations: write` and `contents: read`). It never checks out the repository, installs packages, or runs `manage.py`, so nothing the build runs can sign. `attach` holds `contents: write` only. The `build` job holds no write token and restores no cache.
- **No exception to SHA pinning.** Every action in every workflow is pinned to a full commit SHA. `config/tests/test_supply_chain.py` no longer allows any tag.
- **A dry run.** A manual run (`workflow_dispatch`) checks and attests the document like a release does, keeps both files as workflow artifacts, and uploads nothing. Its attestation names the branch it ran on, so a check against a release tag refuses it.
- **How a partner checks it.** With the GitHub CLI: `gh attestation verify openapi.json --repo openpickleball/backend --signer-workflow openpickleball/backend/.github/workflows/release.yml --source-ref refs/tags/vX.Y.Z`. Without a GitHub login, with cosign and the bundle: `cosign verify-blob-attestation --bundle openapi.sigstore.json --type slsaprovenance1 --certificate-identity https://github.com/openpickleball/backend/.github/workflows/release.yml@refs/tags/vX.Y.Z --certificate-oidc-issuer https://token.actions.githubusercontent.com openapi.json` (CONTRIBUTING.md, "API schema"). The partner docs build uses cosign, pinned by version and checksum.

## Consequences

- A release from a tag on a commit that includes this change carries `openapi.json` and `openapi.sigstore.json`. `v0.1.0` carries the document only, and `v0.1.1`'s Release run failed, so neither has an attestation. The first release after this change is the first one partner-docs can publish.
- The provenance is SLSA Build Level 2, not Level 3: it is signed by a job in this repository's workflow, not by a reusable workflow the repository cannot change. Keeping the signing job free of project code and every action pinned by SHA narrows that gap.
- Scorecard's Signed-Releases check looks for asset names. It counts an `*.intoto.jsonl` asset as provenance and a `*.sigstore.json` asset as a signature, so that check may score lower than it would have under ADR 0111.
- The attestation is recorded in the public Rekor transparency log, with the repository's name. The repository is public, so this reveals nothing new.
- If the attest step fails, the release run fails and nothing is attached. Rerun the run once the cause is fixed.
