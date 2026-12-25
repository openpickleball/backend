"""Tests for scripts/deploy_image.py, the deploy workflow's helper (#63).

`pin` sets every backend component of an app spec to one image digest.
`status` reads App Platform's deployments and says whether the deploy of
that digest went live, failed, or is still pending.
"""

import ast
import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import deploy_image

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SPEC_PATH = BASE_DIR / ".do" / "production.yaml"

DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
BACKEND = {
    "registry_type": "GHCR",
    "registry": "openpickleball",
    "repository": "backend",
}
PINNED = {**BACKEND, "digest": DIGEST}


def _spec() -> dict[str, Any]:
    """A made-up app spec shaped like the live one."""
    tagged = {**BACKEND, "tag": "main"}
    return {
        "name": "open-backend-production",
        "region": "nyc",
        "services": [{"name": "web", "image": dict(tagged), "http_port": 8000}],
        "workers": [
            {"name": "worker", "image": dict(tagged)},
            {"name": "beat", "image": dict(tagged)},
        ],
        "jobs": [
            {"name": "migrate", "kind": "PRE_DEPLOY", "image": dict(tagged)},
        ],
        "static_sites": [
            {
                "name": "app",
                "git": {"repo_clone_url": "https://example.org/x.git"},
            }
        ],
        "envs": [{"key": "DJANGO_SECRET_KEY", "type": "SECRET", "value": "EV[1:x]"}],
    }


def _images(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        component["name"]: component.get("image")
        for kind in ("services", "workers", "jobs")
        for component in spec.get(kind, [])
    }


# pin ---------------------------------------------------------------------


def test_pin_replaces_the_tag_with_the_digest_everywhere() -> None:
    pinned, changed = deploy_image.pin_spec(_spec(), DIGEST)

    assert changed is True
    assert _images(pinned) == dict.fromkeys(
        ("web", "worker", "beat", "migrate"), PINNED
    )


def test_pin_keeps_other_image_keys() -> None:
    spec = _spec()
    spec["services"][0]["image"]["registry_credentials"] = "EV[1:made-up]"

    pinned, _ = deploy_image.pin_spec(spec, DIGEST)

    assert pinned["services"][0]["image"] == {
        **PINNED,
        "registry_credentials": "EV[1:made-up]",
    }


def test_pin_leaves_everything_else_alone() -> None:
    spec = _spec()

    pinned, _ = deploy_image.pin_spec(spec, DIGEST)

    for kind in ("services", "workers", "jobs"):
        for component in pinned[kind]:
            component.pop("image")
    expected = _spec()
    for kind in ("services", "workers", "jobs"):
        for component in expected[kind]:
            component.pop("image")
    assert pinned == expected
    # The input is not changed in place.
    assert spec == _spec()


def test_pin_leaves_a_component_with_another_image_alone() -> None:
    spec = _spec()
    other = {"registry_type": "DOCKER_HUB", "registry": "library", "repository": "x"}
    spec["workers"].append({"name": "extra", "image": {**other, "tag": "1"}})

    pinned, _ = deploy_image.pin_spec(spec, DIGEST)

    assert _images(pinned)["extra"] == {**other, "tag": "1"}


def test_pin_of_an_already_pinned_spec_is_unchanged() -> None:
    once, _ = deploy_image.pin_spec(_spec(), DIGEST)

    twice, changed = deploy_image.pin_spec(once, DIGEST)

    assert changed is False
    assert twice == once


def test_pin_to_a_new_digest_is_changed() -> None:
    once, _ = deploy_image.pin_spec(_spec(), DIGEST)

    other, changed = deploy_image.pin_spec(once, OTHER_DIGEST)

    assert changed is True
    assert _images(other)["web"] == {**BACKEND, "digest": OTHER_DIGEST}


@pytest.mark.parametrize(
    "digest",
    [
        "",
        "sha256:" + "a" * 63,
        "sha256:" + "A" * 64,
        "sha512:" + "a" * 64,
        "a" * 64,
        "sha256:" + "a" * 64 + "\n",
        "main",
    ],
)
def test_pin_refuses_a_malformed_digest(digest: str) -> None:
    with pytest.raises(deploy_image.DeployError, match="digest"):
        deploy_image.pin_spec(_spec(), digest)


@pytest.mark.parametrize("name", ["web", "worker", "beat", "migrate"])
def test_pin_refuses_a_spec_missing_a_component(name: str) -> None:
    spec = _spec()
    for kind in ("services", "workers", "jobs"):
        spec[kind] = [item for item in spec[kind] if item["name"] != name]

    with pytest.raises(deploy_image.DeployError, match=name):
        deploy_image.pin_spec(spec, DIGEST)


def test_pin_refuses_a_required_component_on_another_image() -> None:
    spec = _spec()
    spec["jobs"][0]["image"]["repository"] = "something-else"

    with pytest.raises(deploy_image.DeployError, match="migrate"):
        deploy_image.pin_spec(spec, DIGEST)


def test_pin_refuses_a_spec_with_no_backend_image() -> None:
    spec = {"name": "x", "static_sites": [{"name": "app"}]}

    with pytest.raises(deploy_image.DeployError, match="no component"):
        deploy_image.pin_spec(spec, DIGEST)


@pytest.mark.parametrize("spec", [None, [], "spec", {"services": "web"}])
def test_pin_refuses_a_malformed_spec(spec: object) -> None:
    with pytest.raises(deploy_image.DeployError):
        deploy_image.pin_spec(spec, DIGEST)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = deploy_image.main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_main_pin_writes_json_and_prints_only_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "live.json"
    source.write_text(json.dumps(_spec()), encoding="utf-8")
    output = tmp_path / "pinned.json"

    code, out, err = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(source)], capsys
    )

    assert (code, out, err) == (0, "changed\n", "")
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written == deploy_image.pin_spec(_spec(), DIGEST)[0]


def test_main_pin_prints_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "live.json"
    source.write_text(
        json.dumps(deploy_image.pin_spec(_spec(), DIGEST)[0]), encoding="utf-8"
    )
    output = tmp_path / "pinned.json"

    code, out, _ = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(source)], capsys
    )

    assert (code, out) == (0, "unchanged\n")
    assert output.exists()


def test_main_pin_reads_the_repository_yaml_spec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "pinned.json"

    code, out, _ = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(SPEC_PATH)], capsys
    )

    assert (code, out) == (0, "changed\n")
    written = json.loads(output.read_text(encoding="utf-8"))
    repo = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    assert written["static_sites"] == repo["static_sites"]
    assert set(_images(written)) == {"web", "worker", "beat", "migrate"}
    assert all(image == PINNED for image in _images(written).values())


def test_main_pin_keeps_the_repository_alerts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "pinned.json"

    code, _, _ = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(SPEC_PATH)], capsys
    )

    assert code == 0
    written = json.loads(output.read_text(encoding="utf-8"))
    repo = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    assert written["alerts"] == repo["alerts"]
    for kind in ("services", "workers"):
        for pinned, original in zip(written[kind], repo[kind], strict=True):
            assert pinned["alerts"] == original["alerts"], original["name"]


@pytest.mark.parametrize(
    ("content", "suffix"),
    [("{not json", ".json"), ("[1, 2]", ".json"), (": : :", ".yaml")],
)
def test_main_pin_refuses_an_unreadable_spec_without_echoing_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, suffix: str
) -> None:
    source = tmp_path / f"live{suffix}"
    source.write_text(content, encoding="utf-8")
    output = tmp_path / "pinned.json"

    code, out, err = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(source)], capsys
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""
    assert err.startswith("deploy_image: ")
    assert content not in err
    assert not output.exists()


def test_main_pin_refuses_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(
        [
            "pin",
            "--digest",
            DIGEST,
            "--output",
            str(tmp_path / "out.json"),
            str(tmp_path / "missing.json"),
        ],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""
    assert "cannot read" in err


def test_main_pin_does_not_echo_a_bad_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "live.json"
    source.write_text(json.dumps(_spec()), encoding="utf-8")
    output = tmp_path / "pinned.json"

    code, out, err = _run(
        [
            "pin",
            "--digest",
            "sha256:made-up-MARKER",
            "--output",
            str(output),
            str(source),
        ],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""
    assert "MARKER" not in err
    assert not output.exists()


def test_main_pin_never_prints_the_spec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    spec["workers"] = [w for w in spec["workers"] if w["name"] != "beat"]
    source = tmp_path / "live.json"
    source.write_text(json.dumps(spec), encoding="utf-8")

    code, out, err = _run(
        ["pin", "--digest", DIGEST, "--output", str(tmp_path / "o.json"), str(source)],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert "EV[" not in out + err
    assert "beat" in err


def test_usage_errors_are_not_read_as_pending(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Exit 2 means "pending" to the deploy workflow's wait loop.
    code, _, _ = _run(["status"], capsys)

    assert code == deploy_image.EXIT_INPUT


# status ------------------------------------------------------------------


def _deployment(
    ident: str, phase: str, created_at: str, digest: str = DIGEST
) -> dict[str, Any]:
    spec, _ = deploy_image.pin_spec(_spec(), digest)
    return {"id": ident, "phase": phase, "created_at": created_at, "spec": spec}


OLD = _deployment("old-1", "ACTIVE", "2026-12-01T10:00:00Z", OTHER_DIGEST)


@pytest.mark.parametrize(
    ("phase", "expected"),
    [
        ("ACTIVE", deploy_image.EXIT_ACTIVE),
        ("ERROR", deploy_image.EXIT_FAILED),
        ("CANCELED", deploy_image.EXIT_FAILED),
        ("SUPERSEDED", deploy_image.EXIT_FAILED),
        ("PENDING_DEPLOY", deploy_image.EXIT_PENDING),
        ("DEPLOYING", deploy_image.EXIT_PENDING),
        ("UNKNOWN", deploy_image.EXIT_PENDING),
    ],
)
def test_status_exit_code_follows_the_phase(phase: str, expected: int) -> None:
    deployments = [_deployment("new-1", phase, "2026-12-03T10:00:00Z"), OLD]

    found = deploy_image.find_deployment(deployments, {"old-1"}, DIGEST)

    assert found == ("new-1", phase)
    assert deploy_image.exit_code(found) == expected


def test_status_with_no_new_deployment_is_pending() -> None:
    found = deploy_image.find_deployment([OLD], {"old-1"}, DIGEST)

    assert found is None
    assert deploy_image.exit_code(found) == deploy_image.EXIT_PENDING


def test_status_ignores_known_deployments() -> None:
    # A redeploy of the same digest: the earlier one must not count.
    earlier = _deployment("earlier", "ACTIVE", "2026-12-02T10:00:00Z")

    assert deploy_image.find_deployment([earlier], {"earlier"}, DIGEST) is None


def test_status_ignores_a_deployment_of_another_digest() -> None:
    other = _deployment("other", "ACTIVE", "2026-12-03T10:00:00Z", OTHER_DIGEST)

    assert deploy_image.find_deployment([other], set(), DIGEST) is None


def test_status_ignores_a_deployment_pinned_only_in_part() -> None:
    partial = _deployment("partial", "ACTIVE", "2026-12-03T10:00:00Z")
    partial["spec"]["workers"][1]["image"] = {**BACKEND, "tag": "main"}

    assert deploy_image.find_deployment([partial], set(), DIGEST) is None


def test_status_takes_the_newest_matching_deployment() -> None:
    first = _deployment("first", "ERROR", "2026-12-03T10:00:00Z")
    second = _deployment("second", "DEPLOYING", "2026-12-03T10:05:00Z")

    found = deploy_image.find_deployment([first, second, OLD], {"old-1"}, DIGEST)

    assert found == ("second", "DEPLOYING")


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"id": "x"},
        {"id": "x", "phase": "ACTIVE", "created_at": "2026-12-03T10:00:00Z"},
        {"id": "x", "phase": "ACTIVE", "spec": None},
        "x",
        None,
    ],
)
def test_status_tolerates_missing_keys(entry: object) -> None:
    assert deploy_image.find_deployment([entry, OLD], {"old-1"}, DIGEST) is None


@pytest.mark.parametrize("deployments", [None, []])
def test_status_tolerates_no_deployments(deployments: object) -> None:
    assert deploy_image.find_deployment(deployments, set(), DIGEST) is None


def _status_files(
    tmp_path: Path, deployments: object, known: object
) -> tuple[Path, Path]:
    deployments_file = tmp_path / "deployments.json"
    deployments_file.write_text(json.dumps(deployments), encoding="utf-8")
    known_file = tmp_path / "known.json"
    known_file.write_text(json.dumps(known), encoding="utf-8")
    return deployments_file, known_file


@pytest.mark.parametrize(
    ("phase", "expected"),
    [("ACTIVE", 0), ("ERROR", 1), ("DEPLOYING", 2)],
)
def test_main_status_prints_the_id_and_phase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], phase: str, expected: int
) -> None:
    new = _deployment("new-1", phase, "2026-12-03T10:00:00Z")
    deployments, known = _status_files(tmp_path, [new, OLD], [OLD])

    code, out, err = _run(
        ["status", "--digest", DIGEST, "--known", str(known), str(deployments)],
        capsys,
    )

    assert (code, out, err) == (expected, f"new-1 {phase}\n", "")


def test_main_status_reads_known_ids_from_deployments_or_a_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    earlier = _deployment("earlier", "ACTIVE", "2026-12-02T10:00:00Z")
    for known in ([earlier], ["earlier"]):
        deployments, known_file = _status_files(tmp_path, [earlier], known)

        code, out, _ = _run(
            [
                "status",
                "--digest",
                DIGEST,
                "--known",
                str(known_file),
                str(deployments),
            ],
            capsys,
        )

        assert (code, out) == (2, "no new deployment yet\n")


def test_main_status_with_null_known_deployments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # doctl prints null for an app with no deployments.
    new = _deployment("new-1", "ACTIVE", "2026-12-03T10:00:00Z")
    deployments, known = _status_files(tmp_path, [new], None)

    code, out, _ = _run(
        ["status", "--digest", DIGEST, "--known", str(known), str(deployments)],
        capsys,
    )

    assert (code, out) == (0, "new-1 ACTIVE\n")


def test_main_status_refuses_a_bad_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deployments, known = _status_files(tmp_path, [], [])

    code, out, _ = _run(
        ["status", "--digest", "nope", "--known", str(known), str(deployments)],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""


def test_main_status_refuses_unreadable_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deployments, known = _status_files(tmp_path, [], [])
    deployments.write_text("{oops", encoding="utf-8")

    code, out, _ = _run(
        ["status", "--digest", DIGEST, "--known", str(known), str(deployments)],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""


# Runs with the runner's python3 ------------------------------------------


def test_script_imports_only_the_standard_library_at_module_level() -> None:
    path = BASE_DIR / "scripts" / "deploy_image.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            names.add(node.module.split(".")[0])
    assert names
    assert names <= set(sys.stdlib_module_names) | {"__future__"}


def test_script_is_valid_python_3_12() -> None:
    path = BASE_DIR / "scripts" / "deploy_image.py"
    ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 12))


def test_pin_does_not_change_its_input() -> None:
    spec = _spec()
    before = copy.deepcopy(spec)

    deploy_image.pin_spec(spec, DIGEST)

    assert spec == before


# Review fixes ------------------------------------------------------------


def test_status_orders_by_time_not_by_text() -> None:
    whole = _deployment("whole", "ERROR", "2026-12-03T10:00:00Z")
    fraction = _deployment("fraction", "DEPLOYING", "2026-12-03T10:00:00.5Z")

    found = deploy_image.find_deployment([fraction, whole], set(), DIGEST)

    assert found == ("fraction", "DEPLOYING")


def test_status_compares_times_across_offsets() -> None:
    # 11:00 at +02:00 is 09:00 UTC, before 10:00 UTC.
    offset = _deployment("offset", "ERROR", "2026-12-03T11:00:00+02:00")
    utc = _deployment("utc", "DEPLOYING", "2026-12-03T10:00:00Z")

    found = deploy_image.find_deployment([offset, utc], set(), DIGEST)

    assert found == ("utc", "DEPLOYING")


@pytest.mark.parametrize("created_at", [None, "yesterday", 7])
def test_status_counts_a_deployment_without_a_time_as_oldest(
    created_at: object,
) -> None:
    undated = _deployment("undated", "DEPLOYING", "x")
    undated["created_at"] = created_at
    if created_at is None:
        del undated["created_at"]

    assert deploy_image.find_deployment([undated], set(), DIGEST) == (
        "undated",
        "DEPLOYING",
    )
    dated = _deployment("dated", "ACTIVE", "2026-12-03T10:00:00Z")
    assert deploy_image.find_deployment([undated, dated], set(), DIGEST) == (
        "dated",
        "ACTIVE",
    )


# error (#471) ------------------------------------------------------------

NO_MESSAGE = "doctl gave no error message"
WITHHELD = "an error message was withheld: it may hold an encrypted value"
# The shape doctl 1.146.0 writes to stdout when a call fails, made-up ids.
UPDATE_ERROR = {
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


def _error(
    tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, str]:
    output = tmp_path / "start.json"
    output.write_text(content, encoding="utf-8")
    return _run(["error", str(output)], capsys)


def test_error_prints_the_detail_of_doctls_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _error(tmp_path, json.dumps(UPDATE_ERROR), capsys)

    assert code == 0
    assert out == UPDATE_ERROR["errors"][0]["detail"] + "\n"
    assert err == ""


def test_error_prints_each_detail_in_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = {"errors": [{"detail": "first made-up error"}, {"detail": "second"}]}

    code, out, _ = _error(tmp_path, json.dumps(data), capsys)

    assert code == 0
    assert out.splitlines() == ["first made-up error", "second"]


def test_error_never_prints_a_spec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A successful update prints the app, live spec and secrets included.
    app = {
        "id": "made-up-app",
        "spec": {
            "name": "SPEC-MARKER",
            "envs": [{"key": "K", "type": "SECRET", "value": "EV[1:made-up:secret]"}],
        },
        "errors": None,
    }
    for data in (app, [app], None):
        code, out, err = _error(tmp_path, json.dumps(data), capsys)

        assert code == 0
        assert out == NO_MESSAGE + "\n"
        assert "SPEC-MARKER" not in out + err
        assert "EV[" not in out + err


def test_error_withholds_a_detail_with_an_encrypted_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = {
        "errors": [
            {"detail": "bad env value EV[1:made-up:secret] in spec"},
            {"detail": "another made-up error"},
        ]
    }

    _, out, err = _error(tmp_path, json.dumps(data), capsys)

    assert out.splitlines() == [WITHHELD, "another made-up error"]
    assert "made-up:secret" not in out + err


def test_error_puts_each_detail_on_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    detail = "one\ntwo\r\n::error::three\tfour\x1b[31m\x85five  six  "
    data = {"errors": [{"detail": detail}]}

    _, out, _ = _error(tmp_path, json.dumps(data), capsys)

    assert out == "one two ::error::three four [31m five six\n"


@pytest.mark.parametrize("content", ["", "not json SPEC-MARKER", "{", "\n"])
def test_error_with_output_that_is_not_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    code, out, err = _error(tmp_path, content, capsys)

    assert code == 0
    assert out == NO_MESSAGE + "\n"
    assert "SPEC-MARKER" not in out + err


def test_error_with_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(["error", str(tmp_path / "missing.json")], capsys)

    assert code == 0
    assert out == NO_MESSAGE + "\n"


@pytest.mark.parametrize(
    "data",
    [
        {"errors": "SPEC-MARKER"},
        {"errors": {"detail": "SPEC-MARKER"}},
        {"errors": []},
        {"errors": [{"detail": 7}, {"title": "SPEC-MARKER"}, "SPEC-MARKER"]},
        {"errors": [{"detail": ""}, {"detail": " \n\t "}]},
        {"errors": [{"detail": ["SPEC-MARKER"]}]},
    ],
)
def test_error_skips_entries_without_a_string_detail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], data: object
) -> None:
    code, out, err = _error(tmp_path, json.dumps(data), capsys)

    assert code == 0
    assert out == NO_MESSAGE + "\n"
    assert "SPEC-MARKER" not in out + err


def test_error_messages_keeps_usable_details_only() -> None:
    data = {"errors": [{"detail": 7}, {"detail": "a made-up error"}]}

    assert deploy_image.error_messages(data) == ["a made-up error"]


# Deeply nested JSON (#471 review) ----------------------------------------

DEEP = "[" * 200000


def test_error_with_json_nested_too_deep(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _error(tmp_path, DEEP, capsys)

    assert code == 0
    assert out == NO_MESSAGE + "\n"
    assert err == ""


def test_load_json_refuses_json_nested_too_deep(tmp_path: Path) -> None:
    path = tmp_path / "deep.json"
    path.write_text(DEEP, encoding="utf-8")

    with pytest.raises(deploy_image.DeployError):
        deploy_image.load_json(path)


def test_main_status_refuses_json_nested_too_deep(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    known = tmp_path / "before.json"
    known.write_text("[]", encoding="utf-8")
    deployments = tmp_path / "deployments.json"
    deployments.write_text(DEEP, encoding="utf-8")

    code, out, err = _run(
        ["status", "--digest", DIGEST, "--known", str(known), str(deployments)],
        capsys,
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""
    assert "[[" not in err


def test_main_pin_refuses_json_nested_too_deep(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "live.json"
    source.write_text(DEEP, encoding="utf-8")
    output = tmp_path / "pinned.json"

    code, out, err = _run(
        ["pin", "--digest", DIGEST, "--output", str(output), str(source)], capsys
    )

    assert code == deploy_image.EXIT_INPUT
    assert out == ""
    assert "[[" not in err
    assert not output.exists()
