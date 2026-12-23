"""A card's token is in no log line and no Sentry event (issue #717).

Anyone who holds it can load that card until it expires (ADR 0149), so it is
kept out wherever a Log in with OPEN consent handle is. Made-up data only.
"""

import json
import logging
from typing import Any, cast

import pytest
from django.test import Client
from sentry_sdk.types import Event, Log, SpanJSON

from apps.embed.cards import card_token
from config import sentry as open_sentry

PREFIX = "/embed/v2/cards/"


@pytest.fixture
def token() -> str:
    return card_token("made-up-client", "P-AAAA-AAAA")


def test_a_refused_request_logs_no_token(
    capsys: pytest.CaptureFixture[str], token: str
) -> None:
    capsys.readouterr()

    assert Client().post(f"{PREFIX}{token}").status_code == 405
    assert Client().get(f"{PREFIX}{token}/more").status_code == 404

    out = capsys.readouterr().out
    assert out.count(PREFIX) >= 2
    assert token not in out
    assert token.split(":")[-1] not in out


def test_a_log_line_with_the_address_has_no_token(
    capsys: pytest.CaptureFixture[str], token: str
) -> None:
    logging.getLogger("django.request").error(
        "Internal Server Error: https://api.example.org%s%s?theme=dark", PREFIX, token
    )

    out = capsys.readouterr().out
    assert PREFIX in out
    assert token.split(":")[-1] not in out


def test_sentry_gets_no_token(token: str) -> None:
    path = f"{PREFIX}{token}"
    event = {
        "message": f"Internal Server Error: {path}",
        "logentry": {"message": f"Error: {path}", "params": [path]},
        "request": {"method": "GET", "url": f"https://api.example.org{path}?size=full"},
    }
    span: dict[str, Any] = {
        "trace_id": "0" * 32,
        "span_id": "1" * 16,
        "name": path,
        "status": "ok",
        "is_segment": False,
        "start_timestamp": 1.0,
        "attributes": {
            "sentry.op": "http.server",
            "url.full": f"https://api.example.org{path}",
            "url.path": path,
        },
    }
    log: dict[str, Any] = {
        "severity_text": "error",
        "body": f"Internal Server Error: {path}",
        "attributes": {"logger.name": "django.request"},
    }

    sent = [
        open_sentry.scrub_event(cast(Event, event)),
        open_sentry.before_send_span(cast(SpanJSON, span), {}),
        open_sentry.before_send_log(cast(Log, log), {}),
    ]

    for one in sent:
        text = json.dumps(one)
        assert PREFIX in text
        assert token.split(":")[-1] not in text
        assert token.split(":")[0] not in text
