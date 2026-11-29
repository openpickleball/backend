"""Review fixes for the structured logs (#66, ADR 0076). Made-up data only."""

import json
import logging
from typing import Any

import pytest


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


# A. Only loggers OPEN trusts log at INFO; every other logger logs
# warnings and above. fido2 logs passkey credential IDs at INFO.


@pytest.mark.parametrize("name", ["fido2.server", "made_up_library.module"])
def test_an_untrusted_logger_writes_no_info_record(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    logging.getLogger(name).info("New credential registered: %s", "ab12cd34ef56")

    assert capsys.readouterr().out == ""


def test_an_untrusted_logger_still_writes_warnings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()

    logging.getLogger("made_up_library.module").warning("made-up warning")

    assert [e["message"] for e in _lines(capsys)] == ["made-up warning"]


@pytest.mark.parametrize(
    "name",
    [
        "apps.made_up",
        "config.made_up",
        "celery.app.trace",
        "celery.worker.strategy",
        "celery.beat",
        "django.request",
    ],
)
def test_a_trusted_logger_writes_info_records(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    logging.getLogger(name).info("made-up info")

    assert [e["logger"] for e in _lines(capsys)] == [name]


def test_the_root_logger_is_at_warning() -> None:
    assert logging.getLogger().level == logging.WARNING
    assert logging.getLogger("oauthlib").level == logging.INFO
