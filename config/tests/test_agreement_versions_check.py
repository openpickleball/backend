"""The check of the agreement versions against openpb.org (#690, ADR 0026).

`scripts/check_agreement_versions.py` compares the default versions in
`config/settings.py` with the ones the published pages show. These tests
never reach the site: every page here is made up, and a fixture refuses
a real request.
"""

import http.client
import re
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any, Self

import pytest
import yaml

from config.tests.test_env_var_table import table_rows
from scripts import check_agreement_versions as check

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github" / "workflows" / "agreement-versions.yml"

TERMS = "TERMS_OF_SERVICE_VERSION"
PRIVACY = "PRIVACY_POLICY_VERSION"
TERMS_URL = "https://openpb.org/terms/"
PRIVACY_URL = "https://openpb.org/privacy/"

# Runs the check on these pages, by URL, and returns its exit code.
Run = Callable[[dict[str, str | Exception]], int]

SETTINGS = f"""
{TERMS} = _version("{TERMS}", 3)
{PRIVACY} = _version("{PRIVACY}", 12)
"""


def _page(version: object) -> str:
    return f"""<!doctype html>
<html><head><title>Agreement</title></head><body>
<h1>Agreement</h1>
<p class="faint">Version {version} · Effective January 5, 2026</p>
<h2>The short version</h2>
<p>We post the new version here with a new version number and date.</p>
</body></html>"""


class Response:
    """What `urlopen` returns, as far as the script uses it."""

    def __init__(self, url: str, body: bytes) -> None:
        self._url = url
        self._body = body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def geturl(self) -> str:
        return self._url

    def read(self, size: int) -> bytes:
        return self._body[:size]


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Refuse real requests and record the waits instead of sleeping."""

    def refuse(url: str) -> Response:
        raise AssertionError(f"a test asked for {url}")

    recorded: list[float] = []
    monkeypatch.setattr(check, "_open", refuse)
    monkeypatch.setattr("time.sleep", recorded.append)
    return recorded


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Run:
    """Run the check on made-up settings and pages."""
    settings = tmp_path / "settings.py"
    settings.write_text(SETTINGS, encoding="utf-8")
    monkeypatch.setattr(check, "SETTINGS_FILE", settings)

    def run_with(pages: dict[str, str | Exception]) -> int:
        def answer(url: str) -> Response:
            page = pages[url]
            if isinstance(page, Exception):
                raise page
            return Response(url, page.encode())

        monkeypatch.setattr(check, "_open", answer)
        return check.main()

    return run_with


# The defaults -------------------------------------------------------------


def test_it_reads_the_defaults_from_the_settings_file() -> None:
    rows = table_rows()
    assert check.default_versions(check.SETTINGS_FILE.read_text("utf-8")) == {
        TERMS: int(rows[TERMS].example),
        PRIVACY: int(rows[PRIVACY].example),
    }


def test_an_environment_value_does_not_hide_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TERMS, "99")
    assert check.default_versions(SETTINGS) == {TERMS: 3, PRIVACY: 12}


@pytest.mark.parametrize(
    "source",
    [
        "",
        SETTINGS + SETTINGS,
        SETTINGS.replace(", 3)", ", LATEST)"),
        SETTINGS.replace(", 3)", ", True)"),
        SETTINGS.replace(f'"{TERMS}"', '"OTHER"'),
        SETTINGS.replace("_version(", "_other("),
        "TERMS_OF_SERVICE_VERSION = (",
    ],
    ids=["missing", "twice", "not-literal", "bool", "name", "helper", "syntax"],
)
def test_defaults_it_cannot_read_are_an_error(source: str) -> None:
    with pytest.raises(check.UnreadableError, match=r"settings\.py"):
        check.default_versions(source)


@pytest.mark.parametrize(
    "later",
    [
        f"{PRIVACY}: int = 30",
        f"{PRIVACY} += 1",
        f"{PRIVACY}, OTHER = 30, 1",
        f"[OTHER, {PRIVACY}] = 1, 30",
        f"OTHER, *{PRIVACY} = 1, 30",
        f"if ({PRIVACY} := 30):\n    pass",
    ],
    ids=["annotated", "augmented", "tuple", "list", "starred", "walrus"],
)
def test_another_assignment_to_a_default_is_an_error(later: str) -> None:
    with pytest.raises(check.UnreadableError, match=PRIVACY):
        check.default_versions(SETTINGS + later + "\n")


# The page -----------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Version 12 · Effective January 5, 2026",
        "Version 12 &middot; Effective January 5, 2026",
        "Version&nbsp;12\n   · <b>Effective</b> January 5, 2026",
        "Version <!-- -->12<!-- --> · Effective January 5, 2026",
    ],
)
def test_it_reads_the_version_a_page_shows(line: str) -> None:
    page = _page(1).replace("Version 1 · Effective January 5, 2026", line)
    assert check.published_version(page) == 12


@pytest.mark.parametrize(
    "page",
    [
        "",
        "<h1>Just a moment</h1>",
        _page("twelve"),
        _page("1.2"),
        _page(0),
        _page("1<b>2</b>"),
        "<p>Version 12, effective January 5, 2026</p>",
        "<script>'Version 12 · Effective January 5, 2026'</script>",
        "<!-- Version 12 · Effective January 5, 2026 -->",
        _page(12) + _page(12),
        _page(11) + _page(12),
    ],
)
def test_a_page_without_exactly_one_version_is_an_error(page: str) -> None:
    with pytest.raises(check.UnreadableError, match="exactly one"):
        check.published_version(page)


# The request --------------------------------------------------------------


def test_it_tries_again_after_a_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    answers: list[Exception | Response] = [
        urllib.error.URLError("down"),
        http.client.IncompleteRead(b""),
        Response(TERMS_URL, b"page"),
    ]

    def answer(url: str) -> Response:
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(check, "_open", answer)

    assert check.fetch(TERMS_URL) == "page"
    assert len(waits) == 2


def test_it_gives_up_after_three_tries(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    asked: list[str] = []

    def answer(url: str) -> Response:
        asked.append(url)
        raise TimeoutError("timed out")

    monkeypatch.setattr(check, "_open", answer)

    with pytest.raises(check.UnreadableError, match="timed out"):
        check.fetch(TERMS_URL)
    assert asked == [TERMS_URL] * 3
    assert len(waits) == 2


@pytest.mark.parametrize(
    "final",
    [
        "http://openpb.org/terms/",
        "https://example.com/terms/",
        "https://openpb.org.example.com/terms/",
    ],
)
def test_it_refuses_a_redirect_off_the_site(
    monkeypatch: pytest.MonkeyPatch, final: str
) -> None:
    monkeypatch.setattr(check, "_open", lambda url: Response(final, b"page"))
    with pytest.raises(check.UnreadableError, match="redirect"):
        check.fetch(TERMS_URL)


def test_it_refuses_a_page_that_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b"a" * (check.MAX_BYTES + 1)
    monkeypatch.setattr(check, "_open", lambda url: Response(url, body))
    with pytest.raises(check.UnreadableError, match="larger"):
        check.fetch(TERMS_URL)


def test_an_http_error_is_reported_as_the_sites_answer(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    def answer(url: str) -> Response:
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)

    monkeypatch.setattr(check, "_open", answer)

    with pytest.raises(check.UnreadableError) as raised:
        check.fetch(TERMS_URL)
    assert str(raised.value) == "the site answered HTTP 404 on each of 3 tries"
    assert len(waits) == 2


# The result ---------------------------------------------------------------


def test_matching_versions_pass(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    assert run({TERMS_URL: _page(3), PRIVACY_URL: _page(12)}) == 0
    output = capsys.readouterr()
    assert f"{TERMS} is 3" in output.out
    assert f"{PRIVACY} is 12" in output.out
    assert output.err == ""


@pytest.mark.parametrize("published", [11, 13])
def test_a_version_out_of_step_fails_in_both_directions(
    run: Run, capsys: pytest.CaptureFixture[str], published: int
) -> None:
    assert run({TERMS_URL: _page(3), PRIVACY_URL: _page(published)}) == 1
    error = capsys.readouterr().err
    assert "Out of step" in error
    assert PRIVACY in error
    assert "12" in error
    assert str(published) in error
    assert TERMS not in error
    assert "Could not read" not in error


@pytest.mark.parametrize("page", [urllib.error.URLError("down"), "<h1>New layout</h1>"])
def test_an_unreadable_page_fails_as_unreadable(
    run: Run, capsys: pytest.CaptureFixture[str], page: str | Exception
) -> None:
    assert run({TERMS_URL: page, PRIVACY_URL: _page(12)}) == 2
    output = capsys.readouterr()
    assert "Could not read" in output.err
    assert TERMS_URL in output.err
    assert "Out of step" not in output.err
    # The other agreement is still reported.
    assert f"{PRIVACY} is 12" in output.out


def test_out_of_step_wins_over_unreadable_and_both_are_reported(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    pages: dict[str, str | Exception] = {
        TERMS_URL: urllib.error.URLError("down"),
        PRIVACY_URL: _page(13),
    }
    assert run(pages) == 1
    error = capsys.readouterr().err
    assert "Could not read" in error
    assert "Out of step" in error


def test_unreadable_settings_fail_as_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(check, "SETTINGS_FILE", tmp_path / "gone.py")
    assert check.main() == 2
    assert "Could not read" in capsys.readouterr().err


# The workflow -------------------------------------------------------------


def _workflow() -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow


def test_the_check_runs_daily_on_main_by_hand_and_when_its_files_change() -> None:
    # PyYAML reads the bare key `on` as True.
    triggers = _workflow()[True]

    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    # Every push to main, whatever it changes.
    assert triggers["push"] == {"branches": ["main"]}
    (schedule,) = triggers["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* \*", schedule["cron"])
    # Other pull requests must not wait on the site.
    paths = triggers["pull_request"]["paths"]
    assert set(paths) == {
        "config/settings.py",
        "scripts/check_agreement_versions.py",
        "config/tests/test_agreement_versions_check.py",
        ".github/workflows/agreement-versions.yml",
    }
    assert all((BASE_DIR / path).is_file() for path in paths)


def test_the_job_runs_the_check_and_can_fail() -> None:
    (job,) = _workflow()["jobs"].values()
    assert job["name"] == "agreement-versions"
    runs = [step for step in job["steps"] if "run" in step]
    assert [step["run"] for step in runs] == [
        "python3 scripts/check_agreement_versions.py"
    ]
    for part in (job, *job["steps"]):
        assert "if" not in part
        assert "continue-on-error" not in part


def test_a_settings_file_that_is_not_utf8_fails_as_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = tmp_path / "settings.py"
    settings.write_bytes(b"\xff")
    monkeypatch.setattr(check, "SETTINGS_FILE", settings)
    assert check.main() == 2
    assert "Could not read the default versions" in capsys.readouterr().err
