"""The image, deploy, and release workflows keep their shape (#63, #399).

`publish-image.yml` builds and pushes the image for each green CI run on
main. `deploy.yml` deploys a `v*` tag's image to production, by digest,
after a reviewer approves. `release.yml` attaches the OpenAPI document,
the partner contract's changelog (ADR 0121), and their build provenance
attestation to each published release (ADR 0120). These
tests pin what keeps them safe: when they run, what they may write,
where the token comes from, and that no `${{ }}` expression is ever
pasted into a shell script.
"""

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from scripts import deploy_image

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOWS = BASE_DIR / ".github" / "workflows"
PUBLISH = WORKFLOWS / "publish-image.yml"
DEPLOY = WORKFLOWS / "deploy.yml"
RELEASE = WORKFLOWS / "release.yml"
SPEC_PATH = BASE_DIR / ".do" / "production.yaml"


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _spec() -> dict[str, Any]:
    data = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    # A job that calls a reusable workflow has no steps.
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


def _runs(workflow: dict[str, Any]) -> str:
    return "\n".join(step["run"] for step in _steps(workflow) if "run" in step)


def _image_name() -> str:
    image = _spec()["services"][0]["image"]
    assert image["registry_type"] == "GHCR"
    return f"ghcr.io/{image['registry']}/{image['repository']}"


# Publish -----------------------------------------------------------------


def test_publish_runs_after_ci_on_main_only() -> None:
    workflow = _load(PUBLISH)
    # PyYAML reads the bare key `on` as True.
    assert workflow[True] == {
        "workflow_run": {
            "workflows": ["CI"],
            "types": ["completed"],
            "branches": ["main"],
        }
    }
    (job,) = workflow["jobs"].values()
    guard = " ".join(job["if"].split())
    for condition in (
        "github.event.workflow_run.event == 'push'",
        "github.event.workflow_run.conclusion == 'success'",
        "github.event.workflow_run.head_branch == 'main'",
        "github.event.workflow_run.head_repository.full_name == github.repository",
    ):
        assert condition in guard
    assert "||" not in guard


def test_publish_builds_the_ci_commit() -> None:
    workflow = _load(PUBLISH)
    (job,) = workflow["jobs"].values()
    assert job["env"]["COMMIT"] == "${{ github.event.workflow_run.head_sha }}"
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    # The trusted branch, never a value from the event (#492). The next
    # steps check the commit is on it, then check the commit out.
    assert checkout["with"]["ref"] == "refs/heads/main"
    for step in job["steps"]:
        if step.get("uses", "").startswith("actions/checkout@"):
            for value in step.get("with", {}).values():
                assert "github.event" not in str(value)
    # The commit comes from the history main's checkout fetched, never from
    # a fetch of an event value.
    assert not re.search(r"git\s+(fetch|pull)", _runs(workflow))


def test_publish_may_write_packages_and_nothing_else() -> None:
    workflow = _load(PUBLISH)
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    # id-token and attestations: the build provenance attestation (#63).
    assert job["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert "environment" not in job


def test_publish_holds_no_digitalocean_credential() -> None:
    text = PUBLISH.read_text(encoding="utf-8")
    assert "DIGITALOCEAN" not in text
    assert "secrets." not in text
    assert "doctl" not in text


def test_publish_passes_the_commit_as_sentry_release() -> None:
    runs = _runs(_load(PUBLISH))
    assert '--build-arg SENTRY_RELEASE="$COMMIT"' in runs


def test_publish_pushes_the_image_the_spec_runs() -> None:
    (job,) = _load(PUBLISH)["jobs"].values()
    assert job["env"]["IMAGE"] == _image_name()
    assert '"$IMAGE:$COMMIT"' in _runs(_load(PUBLISH))


def test_publish_never_overwrites_a_tag() -> None:
    (job,) = _load(PUBLISH)["jobs"].values()
    pushes = [step for step in job["steps"] if "docker push" in step.get("run", "")]
    assert pushes
    for step in pushes:
        assert "steps.existing.outputs.digest == ''" in step["if"]


# Deploy ------------------------------------------------------------------


def test_deploy_runs_on_version_tags_and_by_hand() -> None:
    workflow = _load(DEPLOY)
    assert workflow[True]["push"] == {"tags": ["v*"]}
    assert "workflow_dispatch" in workflow[True]
    assert set(workflow[True]) == {"push", "workflow_dispatch"}
    # A run by hand from a branch deploys nothing.
    image = workflow["jobs"]["image"]
    assert image["if"] == "startsWith(github.ref, 'refs/tags/v')"


def test_deploy_runs_one_at_a_time_and_never_cancels() -> None:
    workflow = _load(DEPLOY)
    # On the deploy job only: a run that deploys nothing (a dispatch from a
    # branch) never becomes the pending run that replaces a queued release.
    assert "concurrency" not in workflow
    assert "concurrency" not in workflow["jobs"]["image"]
    concurrency = workflow["jobs"]["deploy"]["concurrency"]
    assert concurrency == {"group": "deploy-production", "cancel-in-progress": False}


def test_deploy_jobs_and_permissions() -> None:
    workflow = _load(DEPLOY)
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert set(jobs) == {"image", "deploy"}
    assert jobs["image"]["permissions"] == {
        "contents": "read",
        "packages": "read",
        "attestations": "read",
    }
    assert "environment" not in jobs["image"]
    assert jobs["deploy"]["needs"] == "image"
    assert jobs["deploy"]["environment"] == "production"
    assert jobs["deploy"]["permissions"] == {"contents": "read"}


def test_only_the_deploy_job_sees_the_token() -> None:
    workflow = _load(DEPLOY)
    image_job = yaml.safe_dump(workflow["jobs"]["image"])
    assert "secrets." not in image_job
    assert "vars." not in image_job
    deploy = workflow["jobs"]["deploy"]
    assert "DIGITALOCEAN_ACCESS_TOKEN" not in deploy.get("env", {})
    with_token = [
        step
        for step in deploy["steps"]
        if "DIGITALOCEAN_ACCESS_TOKEN" in step.get("env", {})
    ]
    assert with_token
    for step in with_token:
        assert (
            step["env"]["DIGITALOCEAN_ACCESS_TOKEN"]
            == "${{ secrets.DIGITALOCEAN_ACCESS_TOKEN }}"
        )
        assert "doctl" in step["run"]
    # Every step that calls doctl gets the token, and no other does.
    for step in deploy["steps"]:
        if "doctl " in step.get("run", ""):
            assert step in with_token
    text = DEPLOY.read_text(encoding="utf-8")
    assert text.count("secrets.") == len(with_token)


def test_deploy_reads_the_app_id_from_the_environment_variable() -> None:
    deploy = _load(DEPLOY)["jobs"]["deploy"]
    app_ids = [
        step["env"]["APP_ID"]
        for step in deploy["steps"]
        if "APP_ID" in step.get("env", {})
    ]
    assert app_ids
    assert set(app_ids) == {"${{ vars.DIGITALOCEAN_APP_ID }}"}


def test_doctl_installs_without_the_token() -> None:
    deploy = _load(DEPLOY)["jobs"]["deploy"]
    (install,) = [
        step
        for step in deploy["steps"]
        if step.get("uses", "").startswith("digitalocean/action-doctl@")
    ]
    assert install["with"] == {"version": "1.146.0", "no_auth": True}
    assert "env" not in install


def test_deploy_pins_with_the_script_and_checks_the_status() -> None:
    runs = _runs(_load(DEPLOY))
    assert "python3 scripts/deploy_image.py pin" in runs
    assert "python3 scripts/deploy_image.py status" in runs
    assert "doctl apps update" in runs
    assert "doctl apps create-deployment" in runs


def test_deploy_waits_for_the_image_the_spec_runs() -> None:
    workflow = _load(DEPLOY)
    assert workflow["env"]["IMAGE"] == _image_name()


def test_deploy_checks_the_primary_domain() -> None:
    workflow = _load(DEPLOY)
    url = urlsplit(workflow["env"]["HEALTH_URL"])
    (primary,) = [
        domain["domain"] for domain in _spec()["domains"] if domain["type"] == "PRIMARY"
    ]
    assert url.scheme == "https"
    assert url.hostname == primary
    assert url.path == "/api/v1/health/ready"


def test_deploy_removes_the_live_spec() -> None:
    deploy = _load(DEPLOY)["jobs"]["deploy"]
    last = deploy["steps"][-1]
    assert last["if"] == "always()"
    assert "rm -" in last["run"]


def test_script_exit_codes_match_the_wait_loop() -> None:
    runs = _runs(_load(DEPLOY))
    assert deploy_image.EXIT_PENDING == 2
    assert deploy_image.EXIT_FAILED == 1
    assert "2) " in runs
    assert "0) " in runs


# Both --------------------------------------------------------------------


@pytest.mark.parametrize("path", [PUBLISH, DEPLOY, RELEASE], ids=lambda path: path.name)
def test_no_expression_inside_a_run_script(path: Path) -> None:
    # Values reach scripts through env, never pasted in (script injection).
    for step in _steps(_load(path)):
        assert "${{" not in step.get("run", ""), step.get("name")


@pytest.mark.parametrize("path", [PUBLISH, DEPLOY, RELEASE], ids=lambda path: path.name)
def test_every_checkout_drops_its_credentials(path: Path) -> None:
    checkouts = [
        step
        for step in _steps(_load(path))
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts
    for step in checkouts:
        assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize("path", [PUBLISH, DEPLOY], ids=lambda path: path.name)
def test_every_job_has_a_timeout(path: Path) -> None:
    for job in _load(path)["jobs"].values():
        assert isinstance(job["timeout-minutes"], int)


@pytest.mark.parametrize("path", [PUBLISH, DEPLOY], ids=lambda path: path.name)
def test_no_uv_and_no_cache(path: Path) -> None:
    # Jobs that push images or hold the deploy token restore no cache.
    text = path.read_text(encoding="utf-8")
    assert "setup-uv" not in text
    assert "actions/cache" not in text


# Release -----------------------------------------------------------------

ATTEST = "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"


def _release_jobs() -> dict[str, Any]:
    jobs = _load(RELEASE)["jobs"]
    assert isinstance(jobs, dict)
    assert set(jobs) == {"build", "attest", "attach"}
    return jobs


def test_release_runs_on_a_published_release_or_by_hand() -> None:
    # PyYAML reads the bare key `on` as True. A manual run is the dry run.
    assert _load(RELEASE)[True] == {
        "release": {"types": ["published"]},
        "workflow_dispatch": None,
    }


def test_release_grants_write_access_per_job_only() -> None:
    assert _load(RELEASE)["permissions"] == {"contents": "read"}
    jobs = _release_jobs()
    # The build reads only: it checks and hashes the document.
    assert "permissions" not in jobs["build"]
    # id-token: write is granted to the signing job alone.
    assert jobs["attest"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert jobs["attach"]["permissions"] == {"contents": "write"}


def test_release_checks_the_document_before_hashing_it() -> None:
    steps = _release_jobs()["build"]["steps"]
    runs = [step.get("run", "") for step in steps]
    check = runs.index("uv run python manage.py export_openapi_schema --check")
    (hash_step,) = [step for step in steps if step.get("id") == "hash"]
    assert steps.index(hash_step) > check
    # The changelog is written before the hash, so it is signed too.
    (changelog,) = [i for i, run in enumerate(runs) if "partner_contract.py" in run]
    assert check < changelog < steps.index(hash_step)
    # The lines name the files as the downloaded copies are named.
    assert hash_step["working-directory"] == "openapi"
    assert "sha256sum openapi.json changelog.md | base64 -w0" in hash_step["run"]
    # A signed asset is built without a restored cache.
    (uv,) = [step for step in steps if "setup-uv" in step.get("uses", "")]
    assert uv["with"]["enable-cache"] is False
    assert "actions/cache" not in RELEASE.read_text(encoding="utf-8")


def test_release_signs_in_a_job_that_runs_no_project_code() -> None:
    job = _release_jobs()["attest"]
    assert job["needs"] == "build"
    assert "if" not in job
    text = yaml.safe_dump(job)
    # The job that can sign never checks out, installs, or runs the code.
    assert "checkout" not in text
    assert "setup-uv" not in text
    assert "manage.py" not in text


def test_release_attests_the_file_the_build_checked() -> None:
    download, check, attest, copy, upload = _release_jobs()["attest"]["steps"]
    assert "download-artifact" in download["uses"]
    assert download["with"] == {"name": "openapi", "path": "release-assets"}
    assert check["working-directory"] == "release-assets"
    assert "--check --strict" in check["run"]
    assert check["env"]["SUBJECTS"] == "${{ needs.build.outputs.subjects }}"
    assert attest["uses"] == ATTEST
    assert attest["with"]["subject-path"].split() == [
        "release-assets/openapi.json",
        "release-assets/changelog.md",
    ]
    assert attest["id"] == "attest"
    assert copy["env"]["BUNDLE"] == "${{ steps.attest.outputs.bundle-path }}"
    assert copy["run"] == 'cp "$BUNDLE" release-assets/openapi.sigstore.json'
    assert "upload-artifact" in upload["uses"]
    assert upload["with"]["path"].split() == [
        "release-assets/openapi.json",
        "release-assets/changelog.md",
        "release-assets/openapi.sigstore.json",
    ]
    assert upload["with"]["if-no-files-found"] == "error"


def test_release_attaches_the_document_only_after_its_attestation() -> None:
    job = _release_jobs()["attach"]
    assert job["needs"] == ["build", "attest"]
    assert job["if"] == "github.event_name == 'release'"
    runs = [step.get("run", "") for step in job["steps"]]
    (check,) = [index for index, run in enumerate(runs) if "sha256sum" in run]
    (upload,) = [index for index, run in enumerate(runs) if "gh release" in run]
    assert check < upload
    assert "--check --strict" in runs[check]
    assert job["steps"][check]["env"]["SUBJECTS"] == (
        "${{ needs.build.outputs.subjects }}"
    )


def test_release_attaches_the_files_the_attest_job_kept() -> None:
    jobs = _release_jobs()
    (upload,) = [
        step
        for step in jobs["attest"]["steps"]
        if "upload-artifact" in step.get("uses", "")
    ]
    download, check, attach = jobs["attach"]["steps"]
    assert "download-artifact" in download["uses"]
    assert download["with"]["name"] == upload["with"]["name"]
    folder = download["with"]["path"]
    assert check["working-directory"] == folder
    assert (
        f" {folder}/openapi.json {folder}/changelog.md {folder}/openapi.sigstore.json "
    ) in attach["run"]


def test_release_jobs_that_run_on_a_runner_have_a_timeout() -> None:
    for job in _release_jobs().values():
        if "runs-on" in job:
            assert isinstance(job["timeout-minutes"], int)


def _release_run(job: str, step_id_or_text: str) -> dict[str, Any]:
    for step in _release_jobs()[job]["steps"]:
        if step.get("id") == step_id_or_text or step_id_or_text in step.get("run", ""):
            assert isinstance(step, dict)
            return step
    raise AssertionError(step_id_or_text)


def _bash_result(
    script: str, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _bash(script: str, cwd: Path, env: dict[str, str]) -> str:
    result = _bash_result(script, cwd, env)
    assert result.returncode == 0, result.stderr
    return result.stdout


CHANGELOG = b"# Partner API changes in v9.9.9\n"


def _hash_and_check(
    tmp_path: Path, attached: bytes, changelog: bytes = CHANGELOG
) -> int:
    """Run the build's hash step, then the attach job's check, as CI would."""
    built = tmp_path / "openapi"
    built.mkdir()
    (built / "openapi.json").write_bytes(
        (BASE_DIR / "openapi" / "openapi.json").read_bytes()
    )
    (built / "changelog.md").write_bytes(CHANGELOG)
    output = tmp_path / "github_output"
    hash_step = _release_run("build", "hash")
    _bash(hash_step["run"], built, {"GITHUB_OUTPUT": str(output)})
    (line,) = output.read_text(encoding="utf-8").splitlines()
    name, subjects = line.split("=", 1)
    assert name == "subjects"
    named = [
        row.split("  ")[1] for row in base64.b64decode(subjects).decode().splitlines()
    ]
    assert named == ["openapi.json", "changelog.md"]
    downloaded = tmp_path / "release-assets"
    downloaded.mkdir()
    (downloaded / "openapi.json").write_bytes(attached)
    (downloaded / "changelog.md").write_bytes(changelog)
    check = _release_run("attach", "sha256sum")
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", check["run"]],
        cwd=downloaded,
        env={"PATH": os.environ["PATH"], "SUBJECTS": subjects},
        capture_output=True,
        check=False,
    ).returncode


def test_release_hash_names_the_asset_and_checks_it(tmp_path: Path) -> None:
    document = (BASE_DIR / "openapi" / "openapi.json").read_bytes()
    assert _hash_and_check(tmp_path, document) == 0


def test_release_refuses_a_changed_document(tmp_path: Path) -> None:
    document = (BASE_DIR / "openapi" / "openapi.json").read_bytes()
    assert _hash_and_check(tmp_path, document + b"\n") != 0


def test_release_refuses_a_changed_changelog(tmp_path: Path) -> None:
    document = (BASE_DIR / "openapi" / "openapi.json").read_bytes()
    assert _hash_and_check(tmp_path, document, CHANGELOG + b"- more\n") != 0


def test_release_changelog_names_the_release_tag_through_env() -> None:
    step = _release_run("build", "partner_contract.py changelog")
    assert step["env"] == {"TAG": "${{ github.event.release.tag_name }}"}
    assert "--tag=$TAG" in step["run"]
    assert "--output openapi/changelog.md" in step["run"]
    (checkout,) = [
        s for s in _release_jobs()["build"]["steps"] if "checkout" in s.get("uses", "")
    ]
    # The earlier release tags, for the comparison.
    assert checkout["with"]["fetch-depth"] == 0


CHECK_TAG = "Check the document's version against the tag"


def _check_tag(
    tmp_path: Path, tag: str, info: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run the build's version check on a document with this `info`."""
    (tmp_path / "openapi").mkdir()
    (tmp_path / "openapi" / "openapi.json").write_text(
        json.dumps({"info": info}), encoding="utf-8"
    )
    run = _step(_load(RELEASE), "build", CHECK_TAG)["run"]
    return _bash_result(run, tmp_path, {"TAG": tag})


def test_release_checks_the_version_before_the_changelog_and_the_hash() -> None:
    steps = _release_jobs()["build"]["steps"]
    step = _step(_load(RELEASE), "build", CHECK_TAG)
    export = _release_run("build", "export_openapi_schema --check")
    changelog = _release_run("build", "partner_contract.py changelog")
    order = [
        steps.index(s) for s in (export, step, changelog, _release_run("build", "hash"))
    ]
    assert order == sorted(order)
    # A failure stops the job, so nothing is signed or attached.
    assert "continue-on-error" not in step
    assert "if" not in step
    # A run by hand on a tag signs with that tag's identity, so its tag is
    # checked too. A dry run from a branch has no tag.
    assert step["env"] == {
        "TAG": "${{ github.event.release.tag_name || "
        "(github.ref_type == 'tag' && github.ref_name) || '' }}"
    }


def test_release_accepts_a_document_that_names_the_tag(tmp_path: Path) -> None:
    result = _check_tag(tmp_path, "v9.8.7", {"version": "9.8.7"})
    assert result.returncode == 0, result.stderr


def test_release_dry_run_without_a_tag_passes(tmp_path: Path) -> None:
    result = _check_tag(tmp_path, "", {"version": "9.8.7"})
    assert result.returncode == 0, result.stderr
    assert "9.8.7" not in result.stdout + result.stderr


@pytest.mark.parametrize("tag", ["v9.8.8", "9.8.7", "v9.8.7-rc1", "v9.8.70"])
def test_release_refuses_a_tag_the_document_does_not_name(
    tmp_path: Path, tag: str
) -> None:
    result = _check_tag(tmp_path, tag, {"version": "9.8.7"})
    assert result.returncode == 1
    (error,) = [
        line for line in result.stdout.splitlines() if line.startswith("::error::")
    ]
    assert f"tag is {tag}," in error
    assert "says 9.8.7." in error


def test_release_refuses_a_document_without_a_version(tmp_path: Path) -> None:
    result = _check_tag(tmp_path, "v9.8.7", {"title": "OPEN API"})
    assert result.returncode != 0
    assert "::error::" in result.stdout


# Review fixes ------------------------------------------------------------

VERIFY_FLAGS = (
    "--repo openpickleball/backend",
    "--signer-workflow openpickleball/backend/.github/workflows/publish-image.yml",
    "--source-ref refs/heads/main",
)


def _step(workflow: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [
        step for step in workflow["jobs"][job]["steps"] if step.get("name") == name
    ]
    (step,) = steps
    return step


def _verify_commands(run: str) -> list[str]:
    """Return each gh attestation verify command, its continuation lines joined."""
    joined = run.replace("\\\n", " ")
    return [
        " ".join(line.split())
        for line in joined.splitlines()
        if "gh attestation verify" in line
    ]


def test_publish_attests_the_pushed_image() -> None:
    (job,) = _load(PUBLISH)["jobs"].values()
    (attest,) = [
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/attest-build-provenance@")
    ]
    assert attest["uses"] == (
        "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"
    )
    assert attest["if"] == "steps.existing.outputs.digest == ''"
    assert attest["with"] == {
        "subject-name": _image_name(),
        "subject-digest": "${{ steps.push.outputs.digest }}",
        "push-to-registry": True,
    }


def test_publish_verifies_an_existing_image() -> None:
    # A foreign image pushed first under the commit's tag never passes.
    existing = _step(_load(PUBLISH), "publish", "Look for an existing image")
    (command,) = _verify_commands(existing["run"])
    assert "oci://$IMAGE@$digest" in command
    for flag in VERIFY_FLAGS:
        assert flag in command
    assert existing["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_deploy_verifies_the_image_before_approval() -> None:
    workflow = _load(DEPLOY)
    verify = _step(workflow, "image", "Verify the image")
    (command,) = _verify_commands(verify["run"])
    assert "oci://$IMAGE@$DIGEST" in command
    for flag in VERIFY_FLAGS:
        assert flag in command
    assert verify["env"]["GH_TOKEN"] == "${{ github.token }}"
    # The image names the tagged commit (the label Publish image sets).
    assert "org.opencontainers.image.revision" in verify["run"]
    steps = [step.get("name") for step in workflow["jobs"]["image"]["steps"]]
    assert steps.index("Verify the image") > steps.index("Wait for the image")


def test_publish_treats_refused_access_as_no_image_yet() -> None:
    existing = _step(_load(PUBLISH), "publish", "Look for an existing image")
    for word in ("not found", "denied", "forbidden", "unauthorized", "403"):
        assert word in existing["run"]


def test_deploy_waits_only_while_the_image_is_not_found() -> None:
    wait = _step(_load(DEPLOY), "image", "Wait for the image")
    assert "2>/dev/null" not in wait["run"]
    assert "not found|manifest unknown|name unknown" in wait["run"]
    assert "denied" not in wait["run"]


def test_a_failed_deployments_list_is_not_fatal() -> None:
    wait = _step(_load(DEPLOY), "deploy", "Wait for the deployment")
    lines = [line for line in wait["run"].splitlines() if "list-deployments" in line]
    assert lines
    for line in lines:
        assert line.lstrip().startswith("if ") or "||" in line


def test_the_wait_records_the_last_deployment_on_every_path() -> None:
    run = _step(_load(DEPLOY), "deploy", "Wait for the deployment")["run"]
    # Written before the exit code is read, so a timeout keeps them too.
    assert run.index('>> "$GITHUB_OUTPUT"') < run.index('case "$code"')


def test_the_summary_shows_a_skipped_readiness_check() -> None:
    summary = _step(_load(DEPLOY), "deploy", "Summary")
    assert summary["env"]["HEALTH"] == "${{ steps.health.outcome }}"
    assert "skipped" in summary["run"]


def test_a_superseded_deployment_has_its_own_message() -> None:
    run = _step(_load(DEPLOY), "deploy", "Wait for the deployment")["run"]
    assert "SUPERSEDED" in run


def test_a_pinning_deploy_updates_the_sources() -> None:
    run = _step(_load(DEPLOY), "deploy", "Start the deployment")["run"]
    (update,) = [line for line in run.splitlines() if "doctl apps update" in line]
    assert "--update-sources" in update


# The attested digest, a rerun's commit, the first release, the timeout ---


def _run(path: Path, job: str, name: str) -> str:
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = [
        step for step in workflow["jobs"][job]["steps"] if step.get("name") == name
    ]
    (step,) = steps
    run = step["run"]
    assert isinstance(run, str)
    return run


def test_push_takes_the_digest_from_what_it_pushed() -> None:
    # Reading the tag back could attest an image someone pushed since.
    run = _run(PUBLISH, "publish", "Push")
    assert "imagetools inspect" not in run
    assert "RepoDigests" in run


def test_a_rerun_checks_the_image_names_this_commit() -> None:
    run = _run(PUBLISH, "publish", "Look for an existing image")
    assert "org.opencontainers.image.revision" in run
    assert '!= "$COMMIT"' in run
    # The message names the recovery for both causes.
    assert "attest step failed" in run
    assert "delete" in run


def test_a_refused_read_explains_the_first_release() -> None:
    run = _run(DEPLOY, "image", "Wait for the image")
    refused = run[run.index("if ! grep") : run.index("exit 1")]
    assert "first" in refused
    assert "rerun Deploy" in refused


def test_the_timeout_records_the_last_deployment() -> None:
    run = _run(DEPLOY, "deploy", "Wait for the deployment")
    start = run.index("if (( SECONDS >= deadline ))")
    timeout = run[start : run.index("exit 1", start)]
    assert "record" in timeout


def test_a_rerun_advises_deletion_only_when_no_attestation_exists() -> None:
    # The image may be the one production pins: a failed API call must
    # never lead to deleting it.
    run = _run(PUBLISH, "publish", "Look for an existing image")
    assert "no attestations found" in run.lower()
    missing = run.index("no attestations found")
    other = run.index("rerun Publish image later")
    advice = [i for i in range(len(run)) if run.startswith("delete that package", i)]
    assert len(advice) == 1
    # The deletion advice belongs to the no-attestation branch, before the
    # branch for any other failure.
    assert missing < advice[0] < other
    assert "no release uses it" in run


def test_a_rerun_reports_an_unreadable_label() -> None:
    run = _run(PUBLISH, "publish", "Look for an existing image")
    assert "::error::Could not read the existing image's revision label" in run


# A failed start shows doctl's error, and only that (#471) ----------------

START = "Start the deployment"
# The shape doctl 1.146.0 writes to stdout when a call fails, made-up ids.
DOCTL_ERROR = {
    "errors": [
        {
            "detail": (
                "PUT https://api.digitalocean.com/v2/apps/"
                "00000000-0000-0000-0000-000000000000: 401 "
                '(request "made-up-request") Unable to authenticate you'
            )
        }
    ]
}
# What a successful update prints: the app, live spec and secrets included.
DOCTL_APP = [
    {
        "id": "made-up-app",
        "spec": {
            "name": "SPEC-MARKER",
            "envs": [{"key": "K", "type": "SECRET", "value": "EV[1:made-up:value]"}],
        },
    }
]
MARKERS = ("SPEC-MARKER", "EV[")
STUB_DOCTL = """#!/bin/bash
printf '%s\\n' "$@" > "$STUB_ARGS"
cat "$STUB_STDOUT"
exit "$STUB_CODE"
"""


def test_the_start_keeps_doctls_output_private() -> None:
    run = _run(DEPLOY, "deploy", START)
    assert run.lstrip().startswith("umask 077")
    assert "/dev/null" not in run
    assert 'out="$work/' in run
    assert "python3 scripts/deploy_image.py error" in run
    calls = [line for line in run.splitlines() if "doctl apps" in line]
    assert len(calls) == 2
    for line in calls:
        assert "-o json" in line
        assert '> "$out"' in line
        assert "code=$?" in line


def _start(
    tmp_path: Path, change: str, stdout: str, code: int, umask: int = 0o022
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the step's script as GitHub runs it, against a stub doctl.

    The script starts with umask (a runner's default, 022, unless given),
    whatever the test process's own umask is.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    doctl = bin_dir / "doctl"
    doctl.write_text(STUB_DOCTL, encoding="utf-8")
    doctl.chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    runner_temp = tmp_path / "runner"
    (runner_temp / "deploy").mkdir(parents=True)
    (runner_temp / "deploy" / "pinned.json").write_text("{}", encoding="utf-8")
    script = tmp_path / "step.sh"
    script.write_text(_run(DEPLOY, "deploy", START), encoding="utf-8")
    canned = tmp_path / "stdout.txt"
    canned.write_text(stdout, encoding="utf-8")
    args = tmp_path / "args.txt"
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=BASE_DIR,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "RUNNER_TEMP": str(runner_temp),
            "APP_ID": "00000000-0000-0000-0000-000000000000",
            "CHANGE": change,
            "STUB_STDOUT": str(canned),
            "STUB_CODE": str(code),
            "STUB_ARGS": str(args),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        preexec_fn=lambda: os.umask(umask),
    )
    return result, args.read_text(encoding="utf-8").splitlines()


EXPECTED_CALL = {
    "changed": ["apps", "update", "00000000-0000-0000-0000-000000000000"],
    "unchanged": ["apps", "create-deployment", "00000000-0000-0000-0000-000000000000"],
}


@pytest.mark.parametrize("change", ["changed", "unchanged"])
def test_a_failed_start_shows_doctls_error(tmp_path: Path, change: str) -> None:
    result, argv = _start(tmp_path, change, json.dumps(DOCTL_ERROR) + "\n", 1)

    assert result.returncode == 1
    detail = DOCTL_ERROR["errors"][0]["detail"]
    assert result.stdout == f"::error::doctl: {detail}\n"
    assert argv[:3] == EXPECTED_CALL[change]
    assert ("--update-sources" in argv) is (change == "changed")
    assert argv[-2:] == ["-o", "json"]


@pytest.mark.parametrize("change", ["changed", "unchanged"])
def test_a_failed_start_never_prints_other_output(tmp_path: Path, change: str) -> None:
    result, _ = _start(tmp_path, change, json.dumps(DOCTL_APP) + "\n", 2)

    assert result.returncode == 2
    assert result.stdout == "::error::doctl: doctl gave no error message\n"
    for marker in MARKERS:
        assert marker not in result.stdout + result.stderr


@pytest.mark.parametrize("change", ["changed", "unchanged"])
def test_a_started_deployment_prints_nothing(tmp_path: Path, change: str) -> None:
    result, argv = _start(tmp_path, change, json.dumps(DOCTL_APP) + "\n", 0)

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    assert argv[:3] == EXPECTED_CALL[change]


@pytest.mark.parametrize("change", ["changed", "unchanged"])
@pytest.mark.parametrize("code", [0, 1])
def test_doctls_output_file_is_private(tmp_path: Path, change: str, code: int) -> None:
    # Started with an open umask, so only the step's own umask keeps it private.
    _start(tmp_path, change, json.dumps(DOCTL_ERROR), code, umask=0o000)

    files = list((tmp_path / "runner" / "deploy").iterdir())
    written = [path for path in files if path.name != "pinned.json"]
    assert len(written) == 1
    assert written[0].stat().st_mode & 0o077 == 0
