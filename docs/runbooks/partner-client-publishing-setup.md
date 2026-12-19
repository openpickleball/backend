# Set up publishing for the partner clients

What the owner does by hand so the client packages of [ADR 0142](../adr/0142-generated-partner-clients.md) can be published (issue #523). Do nothing here until that record is approved.

No step costs money. No step creates a token or a secret: if a page offers one, you do not need it. The registry pages were checked on 2026-12-19 and may change.

## Part 1: after ADR 0142 is approved

### 1. Settle the backend's version scheme

A decision, not an account. The [contributing guide](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md#releases-and-versioning) says calendar versions, and the releases are `v0.1.x`. Keep one and correct the other, and add a row for `clients` to the same table. Moving from `0.x` to calendar versions later still works. Moving back does not: once a client is published as `2026.12.0`, a lower number looks older to both registries.

### 2. Create the GitHub repository

Needs: an owner of the `openpickleball` organization.

1. Create `openpickleball/clients`: **public**, with the **Apache License 2.0** and a README. Provenance needs a public repository. The license is already decided ([how OPEN is licensed](https://github.com/openpickleball/.github/blob/main/LICENSING.md)).
2. Give the `maintainers` team the Maintain role.
3. Add a `main` ruleset: pull requests only, no force pushes, and no deletion, with an **empty bypass list**. Do not copy the backend's ruleset: it lets an admin push to `main` directly, and here a push to `main` can change what gets published. Add the required checks once its workflows exist.
4. Add a tag ruleset for `v*` that blocks updating and deleting a tag. Do not restrict creating them, or make sure the release workflow may: it creates each tag itself.
5. Under Settings, Environments, create `release`:
   - Required reviewers: the same people as the engine's `pypi` environment.
   - Prevent self-review: off, while one person may both start and approve a release.
   - Allow administrators to bypass: off, so no release skips the approval.
   - Deployment branches and tags: selected, with `main` only.
   - No secrets and no variables.

The organization's list of allowed actions already covers what the release needs (GitHub's own actions, `astral-sh/setup-uv`, and `pypa/gh-action-pypi-publish`).

### 3. Create the npm organization

Needs: an npm account with two-factor authentication. By creating it you accept npm's terms.

1. Sign in at npmjs.com, or create an account. Turn on two-factor authentication, with a security key if you have one. Keep the recovery codes offline.
2. From the profile menu, choose **Add an Organization**. Name it `openpickleball` and choose the free **Unlimited public packages** plan.
3. If the name is taken, stop and say so on #523: the npm package name in ADR 0142 has to change.

This protects every `@openpickleball/` name. The package itself comes in part 2.

### 4. Check the PyPI account

Needs: the PyPI account that owns `openpickleball-engine`, with two-factor authentication. You already accepted PyPI's terms with that account.

Nothing to create yet. PyPI does not hold a name until something is published to it, so `openpickleball-client` can still be taken until part 2.

Optional: ask for a PyPI organization, which is free for community projects. A PyPI administrator approves it, with no promised time, so do not wait for it.

### 5. Name a second person

[Governance](https://github.com/openpickleball/.github/blob/main/GOVERNANCE.md#account-recovery) says two people must be able to recover each asset. Invite a second owner, with their own login and two-factor authentication, to the npm organization now and to the PyPI project after part 2. Add both assets to the table on that page.

Then comment on #523 that part 1 is done. The release workflow can be built.

## Part 2: when the release workflow is merged

The workflow starts looking for releases as soon as it is merged. Approve nothing before step 9.

Do this only when `.github/workflows/release.yml` is on `main` in `openpickleball/clients`, its dry run passes, and you can approve a release the same day. An npm trusted publisher stops working if it has not published within **2 days**. If that happens, delete it on npm, add it again (step 8), and release.

### 6. Add the PyPI publisher

1. On pypi.org, open your account's **Publishing** page. It is in the account sidebar, not in a project.
2. Add a pending publisher for GitHub Actions:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `openpickleball-client` |
   | Owner | `openpickleball` |
   | Repository name | `clients` |
   | Workflow name | `release.yml` |
   | Environment name | `release` |

The first release creates the project. If someone takes the name first, PyPI cancels the pending publisher: stop and say so on #523.

### 7. Create the npm package

npm cannot add a trusted publisher to a package that does not exist, so you publish one empty version by hand. This is the only publish from a person's computer.

1. In a new, empty folder, make a `package.json` with exactly this:

   ```json
   {
     "name": "@openpickleball/client",
     "version": "0.0.0",
     "description": "Placeholder. The first release of the OPEN partner API client is on its way.",
     "license": "Apache-2.0",
     "repository": { "type": "git", "url": "git+https://github.com/openpickleball/clients.git" }
   }
   ```

2. Run `npm login`, then `npm publish --access public`, and confirm with two-factor.
3. Run `npm logout`.

### 8. Add the npm publisher

1. On npmjs.com, open the package's **Settings** and find **Trusted Publisher**. Choose GitHub Actions:

   | Field | Value |
   | --- | --- |
   | Organization or user | `openpickleball` |
   | Repository | `clients` |
   | Workflow filename | `release.yml` |
   | Environment name | `release` |
   | Allowed actions | also allow `npm publish` |

2. Check every field. npm does not check them when you save, and a publisher cannot be edited, only deleted and added again.

### 9. Make the first release

1. In `openpickleball/clients`, look for a Release run that is already waiting for approval, and use that one. If there is none, start one by hand from `main`. It takes the newest backend release, so you do not wait for a new one.
2. Read the run's summary, then approve it. One approval publishes to both.
3. Check that both pages show the version and its provenance:
   - `https://pypi.org/project/openpickleball-client/`
   - `https://www.npmjs.com/package/@openpickleball/client`
4. On npm, under **Settings**, **Publishing access**, choose **Require two-factor authentication and disallow tokens**. Trusted publishing keeps working.
5. Deprecate the empty version. Run `npm login`, then `npm deprecate @openpickleball/client@0.0.0 "Placeholder, use a later version"`, then `npm logout`.
6. Invite the second owner to the PyPI project (step 5).

## Every release after that

The workflow looks for a new backend release each day and waits for one approval. Read the summary and approve. To skip the wait, run it by hand.

If only one registry got the version, open that same run and choose **Re-run failed jobs** as soon as you can, and within 14 days. It may ask for your approval again. Do not start a new run for it.

If no run has started for a new release after a day, check that GitHub has not turned the schedule off: it does that after 60 days with no activity in the repository.
