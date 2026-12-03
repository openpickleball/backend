"""Second review of the image and deploy workflows (issue #63).

Each test reproduces one finding: the attested digest must be the one
this job pushed, a rerun must check the image's commit, the first
release's refused read must say what to do, and the wait's timeout must
record the last deployment it saw.
"""

from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOWS = BASE_DIR / ".github" / "workflows"
PUBLISH = WORKFLOWS / "publish-image.yml"
DEPLOY = WORKFLOWS / "deploy.yml"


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
