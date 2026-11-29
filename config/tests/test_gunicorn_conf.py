"""Tests for gunicorn.conf.py (issue #10).

gunicorn reads gunicorn.conf.py from the working directory, so
`uv run gunicorn` at the repo root needs no arguments. The port and the
worker count come from PORT and WEB_CONCURRENCY. A bad PORT, or a
WEB_CONCURRENCY that is a number below 1, stops startup with an error
that names the variable and never echoes it. gunicorn itself parses
WEB_CONCURRENCY with int() before it reads this file, so a blank or
non-integer value stops startup with gunicorn's own error
(test_gunicorn_startup.py runs the real gunicorn).
"""

import json
import logging
import logging.config
import runpy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.utils.log import configure_logging

CONF = Path(__file__).resolve().parent.parent.parent / "gunicorn.conf.py"


def _load(monkeypatch: pytest.MonkeyPatch, **values: str | None) -> dict[str, Any]:
    for name in ("PORT", "WEB_CONCURRENCY"):
        value = values.get(name)
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    return runpy.run_path(str(CONF))


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    conf = _load(monkeypatch)
    assert conf["wsgi_app"] == "config.wsgi:application"
    assert conf["bind"] == "0.0.0.0:8000"
    assert conf["workers"] == 2


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_port_means_unset(monkeypatch: pytest.MonkeyPatch, blank: str) -> None:
    conf = _load(monkeypatch, PORT=blank)
    assert conf["bind"] == "0.0.0.0:8000"


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_web_concurrency_is_refused(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    # gunicorn refuses a blank value before this file loads, so the file
    # must not claim blank means the default.
    with pytest.raises(ValueError, match="WEB_CONCURRENCY"):
        _load(monkeypatch, WEB_CONCURRENCY=blank)


def test_port_and_workers_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conf = _load(monkeypatch, PORT="9000", WEB_CONCURRENCY="4")
    assert conf["bind"] == "0.0.0.0:9000"
    assert conf["workers"] == 4


@pytest.mark.parametrize("port", ["1", "65535", " 8765 "])
def test_port_range_edges_are_accepted(
    monkeypatch: pytest.MonkeyPatch, port: str
) -> None:
    conf = _load(monkeypatch, PORT=port)
    assert conf["bind"] == f"0.0.0.0:{port.strip()}"


# Made-up bad values. Each is checked against the error message.
BAD_PORTS = ["0", "65536", "abc", "-1", "1.5", "80x", "+80", "٨٠", "99999999"]
# Values gunicorn's own int() accepts, but this file refuses.
BAD_WORKERS = ["0", "-1", "-0", "+2", "٤"]


@pytest.mark.parametrize("value", BAD_PORTS)
def test_bad_port_fails_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValueError, match="PORT") as error:
        _load(monkeypatch, PORT=value)
    assert value not in str(error.value)


@pytest.mark.parametrize("value", BAD_WORKERS)
def test_bad_web_concurrency_fails_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValueError, match="WEB_CONCURRENCY") as error:
        _load(monkeypatch, WEB_CONCURRENCY=value)
    assert value not in str(error.value)


# Logging (#66, ADR 0076): gunicorn's own records are JSON lines on
# stdout, with the formatter the app uses, and there is no access log
# (its lines would carry query strings).


def _apply_gunicorn_logging(conf: dict[str, Any]) -> None:
    """Apply logconfig_dict the way gunicorn's glogging.Logger.setup does."""
    from gunicorn.glogging import CONFIG_DEFAULTS  # type: ignore[import-untyped]

    config = CONFIG_DEFAULTS.copy()
    config.update(conf["logconfig_dict"])
    logging.config.dictConfig(config)


@pytest.fixture
def restore_logging() -> Iterator[None]:
    yield
    for name in ("gunicorn.error", "gunicorn.access"):
        logger = logging.getLogger(name)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
    configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)


def test_gunicorn_logs_json_to_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    conf = _load(monkeypatch)
    config = conf["logconfig_dict"]

    assert config["formatters"]["json"]["()"] == "config.logging.JsonFormatter"
    assert config["handlers"]["stdout"]["class"] == "config.logging.StdoutHandler"
    assert config["loggers"]["gunicorn.error"]["handlers"] == ["stdout"]
    assert config["loggers"]["gunicorn.error"]["propagate"] is False
    assert config["root"]["handlers"] == ["stdout"]
    assert "accesslog" not in conf


@pytest.mark.usefixtures("restore_logging")
def test_a_gunicorn_error_record_is_a_json_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _apply_gunicorn_logging(_load(monkeypatch))
    capsys.readouterr()

    logging.getLogger("gunicorn.error").info("Booting worker with pid: %s", 42)

    (line,) = capsys.readouterr().out.splitlines()
    entry = json.loads(line)
    assert entry["logger"] == "gunicorn.error"
    assert entry["message"] == "Booting worker with pid: 42"


@pytest.mark.usefixtures("restore_logging")
def test_the_access_log_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _apply_gunicorn_logging(_load(monkeypatch))
    capsys.readouterr()

    logging.getLogger("gunicorn.access").info('"GET /?email=a@example.com" 200')

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
