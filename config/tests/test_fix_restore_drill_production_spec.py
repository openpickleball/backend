"""The restore drill reads production's cluster names safely (#67).

The first regex missed `- cluster_name: x` (the key first in a list
item), read the next line's key for an empty `cluster_name:`, and kept a
trailing comment. A spec that could not be read or decoded either looked
like a connection error or escaped as a traceback. The drill now reads
those forms right and fails closed, naming .do/production.yaml, when the
spec exists but cannot be read or names no cluster. A missing spec still
skips the cluster name check.
"""

import io
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from config.tests.test_restore_drill import ENVIRON, FakePopen
from scripts import restore_drill as drill


def _spec(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "production.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("databases:\n  - cluster_name: open-production-pg\n", ["open-production-pg"]),
        ("  -\tcluster_name:\topen-a\n", ["open-a"]),
        ("    cluster_name: open-b # the Postgres cluster\n", ["open-b"]),
        ("    cluster_name: open-c#note\n", ["open-c"]),
        ('    cluster_name: "open-d" # quoted\n', ["open-d"]),
        (
            "  - cluster_name:\n    db_name: open\n  - cluster_name: open-e\n",
            ["open-e"],
        ),
    ],
)
def test_the_cluster_names_are_read_from_each_form(
    tmp_path: Path, text: str, names: list[str]
) -> None:
    assert drill.production_cluster_names(_spec(tmp_path, text)) == names


@pytest.mark.parametrize(
    "text",
    ["databases:\n  - cluster_name:\n    db_name: open\n", "name: open\n", ""],
)
def test_a_spec_that_names_no_cluster_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(drill.DrillError) as excinfo:
        drill.production_cluster_names(_spec(tmp_path, text))

    assert ".do/production.yaml" in str(excinfo.value)


def test_a_spec_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "production.yaml"
    path.write_bytes(b"cluster_name: open-\xff\xfe\n")

    with pytest.raises(drill.DrillError) as excinfo:
        drill.production_cluster_names(path)

    assert ".do/production.yaml" in str(excinfo.value)


def test_a_spec_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "production.yaml"
    path.mkdir()

    with pytest.raises(drill.DrillError) as excinfo:
        drill.production_cluster_names(path)

    assert ".do/production.yaml" in str(excinfo.value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_a_spec_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    path = _spec(tmp_path, "cluster_name: open-f\n")
    path.chmod(0)
    try:
        with pytest.raises(drill.DrillError) as excinfo:
            drill.production_cluster_names(path)
    finally:
        path.chmod(0o600)

    assert ".do/production.yaml" in str(excinfo.value)


def test_a_missing_spec_still_skips_the_check(tmp_path: Path) -> None:
    assert drill.production_cluster_names(tmp_path / "missing.yaml") == []


@pytest.mark.parametrize("kind", ["not utf-8", "directory", "no cluster"])
def test_main_refuses_a_bad_spec_before_connecting(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "production.yaml"
    if kind == "not utf-8":
        path.write_bytes(b"\xff\xfe")
    elif kind == "directory":
        path.mkdir()
    else:
        path.write_text("name: open\n", encoding="utf-8")
    inspected: list[str] = []

    def inspect(target: drill.Target) -> drill.Inspection:
        inspected.append(target.host)
        return drill.Inspection(tables=0, app_sessions=0)

    popen = FakePopen()
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            ["check"],
            environ=ENVIRON,
            popen=popen,
            inspect=inspect,
            production_spec=path,
        )

    assert code == 1
    assert ".do/production.yaml" in out.getvalue()
    assert "reaching the target" not in out.getvalue()
    assert inspected == []
    assert popen.calls == []
