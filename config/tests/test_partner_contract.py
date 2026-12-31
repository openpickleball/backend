"""The partner contract check and changelog (ADR 0121, #521).

`scripts/partner_contract.py` cuts each OpenAPI document down to the
operations that accept `PartnerAuth` and hands both to oasdiff. The
`partner-contract` job (`api-contract.yml`) fails on a breaking change
unless the pull request carries the decision label, and the release
workflow attaches the changelog. These tests pin the scope, the tag
choice, the exit codes, and the workflow's shape. oasdiff itself is
replaced by a stub that records its arguments.
"""

import json
import re
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import partner_contract

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github" / "workflows" / "api-contract.yml"
RELEASE = BASE_DIR / ".github" / "workflows" / "release.yml"
INSTALL = BASE_DIR / "scripts" / "install_oasdiff.sh"
DOCUMENT = BASE_DIR / "openapi" / "openapi.json"


def _operations(document: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (method, path)
        for path, item in document["paths"].items()
        for method in item
        if method in partner_contract.METHODS
    }


# Scope -------------------------------------------------------------------


def test_the_contract_is_every_partner_auth_operation_and_nothing_else() -> None:
    document = json.loads(DOCUMENT.read_text(encoding="utf-8"))
    kept = _operations(partner_contract.partner_document(document))
    expected = {
        (method, path)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if any("PartnerAuth" in entry for entry in operation.get("security", []))
    }
    assert kept == expected
    # The three Log in with OPEN operations are inside it (ADR 0121, "Scope").
    assert ("get", "/api/v1/me") in kept
    assert ("get", "/api/v1/me/eligibility") in kept
    assert ("put", "/api/v1/me/platform-link") in kept
    # The rating card addresses are the one other path (ADR 0149).
    assert ("post", "/api/v1/rating-cards") in kept
    assert all(
        path.startswith(("/api/v1/partner/", "/api/v1/me"))
        or path == "/api/v1/rating-cards"
        for _, path in kept
    )
    # First-party operations are cut out.
    assert ("get", "/api/v1/me/player") not in kept


def test_a_path_keeps_its_shared_keys_and_drops_other_operations() -> None:
    document = {
        "openapi": "3.1.0",
        "paths": {
            "/a": {
                "parameters": [{"name": "x", "in": "query"}],
                "get": {"security": [{"PartnerAuth": ["ratings:read"]}]},
                "post": {"security": [{"SessionAuth": []}]},
            },
            "/b": {"get": {"security": [{"SessionAuth": []}]}},
            "/c": {"get": {}},
        },
        "components": {"schemas": {"S": {}}},
    }
    result = partner_contract.partner_document(document)
    assert result["paths"] == {
        "/a": {
            "parameters": [{"name": "x", "in": "query"}],
            "get": {"security": [{"PartnerAuth": ["ratings:read"]}]},
        }
    }
    assert result["components"] == {"schemas": {"S": {}}}
    # The input is not changed.
    assert set(document["paths"]) == {"/a", "/b", "/c"}


# Tags --------------------------------------------------------------------


TAGS = ["v0.1.0", "v0.1.10", "v0.1.2", "v0.2.0-rc1", "vnext", "v0.1.9"]


def test_newest_tag_compares_numbers() -> None:
    assert partner_contract.newest_tag(TAGS) == "v0.1.10"


def test_newest_tag_before_a_release() -> None:
    assert partner_contract.newest_tag(TAGS, before="v0.1.10") == "v0.1.9"
    assert partner_contract.newest_tag(TAGS, before="v0.1.0") is None


def test_newest_tag_of_none() -> None:
    assert partner_contract.newest_tag([]) is None


def test_before_must_be_a_release_tag() -> None:
    with pytest.raises(partner_contract.ContractError):
        partner_contract.newest_tag(TAGS, before="main")


# Check and changelog, with a stub oasdiff ---------------------------------


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """An oasdiff stand-in, a checked-out document, and a tagged one."""
    record = tmp_path / "args.json"
    script = tmp_path / "oasdiff"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"open({str(record)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "sys.stdout.write(os.environ.get('STUB_OUT', ''))\n"
        "sys.exit(int(os.environ.get('STUB_EXIT', '0')))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    checkout = tmp_path / "checkout"
    (checkout / "openapi").mkdir(parents=True)
    document = {"openapi": "3.1.0", "paths": {}}
    (checkout / "openapi" / "openapi.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(partner_contract, "release_tags", lambda: ["v0.1.0", "v0.1.1"])
    shown: list[str] = []

    def fake_git(*args: str) -> str:
        assert args[0] == "show"
        shown.append(args[1])
        return json.dumps(document)

    monkeypatch.setattr(partner_contract, "_git", fake_git)
    return {"oasdiff": str(script), "record": record, "shown": shown}


def _args(stub: dict[str, Any]) -> list[str]:
    args = json.loads(stub["record"].read_text(encoding="utf-8"))
    assert isinstance(args, list)
    return args


def test_check_passes_without_a_breaking_change(stub: dict[str, Any]) -> None:
    assert partner_contract.main(["check", "--oasdiff", stub["oasdiff"]]) == 0
    # The newest release, as committed at that tag.
    assert stub["shown"] == ["v0.1.1:openapi/openapi.json"]
    args = _args(stub)
    assert args[0] == "breaking"
    assert args[args.index("--fail-on") + 1] == "WARN"
    assert args[args.index("--deprecation-days-stable") + 1] == "180"
    assert args[args.index("--severity-levels") + 1] == str(partner_contract.LEVELS)
    assert "--allow-external-refs=false" in args


def test_check_fails_on_a_breaking_change(
    stub: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("STUB_EXIT", "1")
    monkeypatch.setenv("STUB_OUT", "error [response-property-removed]\n")
    assert partner_contract.main(["check", "--oasdiff", stub["oasdiff"]]) == 1
    out = capsys.readouterr().out
    assert "response-property-removed" in out
    assert partner_contract.LABEL in out


def test_the_label_lets_a_breaking_change_pass(
    stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_EXIT", "1")
    assert (
        partner_contract.main(["check", "--approved", "--oasdiff", stub["oasdiff"]])
        == 0
    )


@pytest.mark.parametrize("approved", [[], ["--approved"]])
def test_an_oasdiff_failure_is_never_approved(
    stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch, approved: list[str]
) -> None:
    monkeypatch.setenv("STUB_EXIT", "102")
    assert (
        partner_contract.main(["check", *approved, "--oasdiff", stub["oasdiff"]]) == 3
    )


def test_check_against_a_named_tag(stub: dict[str, Any]) -> None:
    assert (
        partner_contract.main(
            ["check", "--base", "v0.1.0", "--oasdiff", stub["oasdiff"]]
        )
        == 0
    )
    assert stub["shown"] == ["v0.1.0:openapi/openapi.json"]


def test_a_missing_oasdiff_is_an_error(stub: dict[str, Any], tmp_path: Path) -> None:
    missing = str(tmp_path / "nothing")
    assert partner_contract.main(["check", "--oasdiff", missing]) == 3


def test_the_release_version_is_not_a_contract_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # info.version moves with every release (#914). oasdiff would list that,
    # and no changelog could say that nothing changed.
    def document(version: str) -> str:
        info = {"title": "OPEN API", "version": version}
        return json.dumps({"openapi": "3.1.0", "info": info, "paths": {}})

    (tmp_path / "openapi").mkdir()
    (tmp_path / "openapi" / "openapi.json").write_text(
        document("0.5.0"), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(partner_contract, "_git", lambda *args: document("0.4.0"))

    base, revision = partner_contract._documents("v0.4.0", tmp_path)

    assert json.loads(base.read_text(encoding="utf-8")) == json.loads(
        revision.read_text(encoding="utf-8")
    )


def test_changelog_compares_with_the_release_before(
    stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(
        "STUB_OUT",
        "# API Changelog 0.1.0 vs. 0.1.0\n\n## API Changes\n- endpoint added\n",
    )
    output = tmp_path / "changelog.md"
    code = partner_contract.main(
        [
            "changelog",
            "--tag",
            "v0.1.1",
            "--output",
            str(output),
            "--oasdiff",
            stub["oasdiff"],
        ]
    )
    assert code == 0
    assert stub["shown"] == ["v0.1.0:openapi/openapi.json"]
    text = output.read_text(encoding="utf-8")
    assert text.startswith("# Partner API changes in v0.1.1\n")
    assert "Compared with v0.1.0." in text
    assert "endpoint added" in text
    # oasdiff's own title names info.version, not the tag.
    assert "API Changelog" not in text
    args = _args(stub)
    assert args[0] == "changelog"
    assert args[args.index("--format") + 1] == "markdown"


def test_changelog_of_the_first_release(stub: dict[str, Any], tmp_path: Path) -> None:
    output = tmp_path / "changelog.md"
    code = partner_contract.main(
        [
            "changelog",
            "--tag",
            "v0.1.0",
            "--output",
            str(output),
            "--oasdiff",
            stub["oasdiff"],
        ]
    )
    assert code == 0
    assert stub["shown"] == []
    assert "The first release." in output.read_text(encoding="utf-8")


def test_changelog_without_a_change(
    stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # oasdiff prints a line even when it lists nothing.
    monkeypatch.setenv(
        "STUB_OUT", "No changes to report, but the specs are different\n"
    )
    output = tmp_path / "changelog.md"
    assert (
        partner_contract.main(
            ["changelog", "--output", str(output), "--oasdiff", stub["oasdiff"]]
        )
        == 0
    )
    # A dry run compares with the newest release.
    assert stub["shown"] == ["v0.1.1:openapi/openapi.json"]
    assert "No change to the partner contract." in output.read_text(encoding="utf-8")


def test_changelog_refuses_a_tag_that_is_not_a_release(
    stub: dict[str, Any], tmp_path: Path
) -> None:
    output = tmp_path / "changelog.md"
    assert (
        partner_contract.main(["changelog", "--tag", "main", "--output", str(output)])
        == 3
    )
    assert not output.exists()


def test_bad_arguments_exit_3() -> None:
    assert partner_contract.main(["nothing"]) == 3


# The levels match ADR 0121 ------------------------------------------------


def test_the_levels_match_what_adr_0121_calls_breaking() -> None:
    levels = dict(
        line.split()
        for line in partner_contract.LEVELS.read_text(encoding="utf-8").splitlines()
    )
    assert levels == {
        # A new response enum value is not breaking: partners tolerate it.
        "response-property-enum-value-added": "info",
        "response-mediatype-enum-value-added": "info",
        # A new HTTP status on an operation is.
        "response-success-status-added": "err",
        "response-non-success-status-added": "err",
    }


# The installer and the workflow -------------------------------------------


def test_oasdiff_is_pinned_and_checksummed() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert re.search(r"^OASDIFF_VERSION=\d+\.\d+\.\d+$", text, re.MULTILINE)
    assert re.search(r"^OASDIFF_SHA256=[0-9a-f]{64}$", text, re.MULTILINE)
    assert "sha256sum -c -" in text
    assert "--proto '=https'" in text


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_both_workflows_install_oasdiff_with_the_script() -> None:
    for path in (WORKFLOW, RELEASE):
        runs = [
            step.get("run", "")
            for job in _load(path)["jobs"].values()
            for step in job.get("steps", [])
        ]
        assert 'sh scripts/install_oasdiff.sh "$RUNNER_TEMP"' in runs, path.name
        assert "oasdiff/releases" not in path.read_text(encoding="utf-8")


def test_the_check_reruns_when_the_label_changes() -> None:
    workflow = _load(WORKFLOW)
    # PyYAML reads the bare key `on` as True.
    assert workflow[True] == {
        "pull_request": {
            "types": ["opened", "synchronize", "reopened", "labeled", "unlabeled"]
        }
    }
    assert workflow["permissions"] == {"contents": "read"}


def test_the_check_job() -> None:
    (job,) = _load(WORKFLOW)["jobs"].values()
    # The name is meant to be a required status check on main.
    assert job["name"] == "partner-contract"
    assert isinstance(job["timeout-minutes"], int)
    assert "permissions" not in job
    checkout, install, compare = job["steps"]
    assert install["run"] == 'sh scripts/install_oasdiff.sh "$RUNNER_TEMP"'
    assert checkout["uses"].startswith("actions/checkout@")
    # The whole history brings the release tags.
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert "setup-uv" not in WORKFLOW.read_text(encoding="utf-8")
    assert compare["env"] == {
        "APPROVED": (
            "${{ contains(github.event.pull_request.labels.*.name, "
            f"'{partner_contract.LABEL}') }}}}"
        )
    }
    assert "partner_contract.py check" in compare["run"]
    for step in job["steps"]:
        assert "${{" not in step.get("run", "")
