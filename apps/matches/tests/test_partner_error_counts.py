"""The errors of real partner requests are counted by their fixed codes, never
by application (#808, ADR 0165, OD2, OD3). Made-up data only."""

import json
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client

from apps.matches.tests.test_partner_api import MATCHES, Scene, _headers, _scene
from apps.matches.tests.test_partner_bulk_submission import _bulk
from apps.partners.views import oauth_endpoint_throttle
from config import request_counters
from config.request_labels import PARTNER_FIELD_CODES
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene() -> Scene:
    return _scene()


@pytest.fixture
def codes(counter_store: CounterStore) -> Callable[[], dict[str, int]]:
    def read() -> dict[str, int]:
        request_counters.flush()
        return {
            name: int(count)
            for key, fields in counter_store.hashes.items()
            if key.startswith("open-counters:web:")
            for name, count in fields.items()
            if name.startswith("partner")
        }

    return read


def _tie(scene: Scene) -> dict[str, Any]:
    return scene.payload(games=[{"team_a": 11, "team_b": 11}])


def test_a_refused_match_counts_its_codes(
    scene: Scene, codes: Callable[[], dict[str, int]]
) -> None:
    response = Client().post(
        MATCHES,
        _tie(scene),
        content_type="application/json",
        headers=_headers(scene.token()),
    )

    assert response.status_code == 422
    fields = {error["code"] for error in response.json()["errors"]}
    assert codes() == {
        "partner:validation_error": 1,
        **{f"partner_field:{code}": 1 for code in fields},
    }
    assert "tie" in fields


def test_a_bulk_request_counts_the_codes_of_each_failed_match(
    scene: Scene, codes: Callable[[], dict[str, int]]
) -> None:
    items = [
        scene.payload(),
        _tie(scene),
        _tie(scene),
        scene.payload(event="EVT-2222-2222"),
        scene.payload(team_a=[{"code": 7}], team_b=[{"code": 8}]),
    ]

    response = _bulk(scene, items)

    assert response.status_code == 200
    failed = response.json()["failed"]
    assert len(failed) == 4
    found = codes()
    assert found["partner_field:tie"] == 2
    # The last match has a code of pydantic's own, which is not in the list.
    assert failed[-1]["errors"][0]["code"] not in PARTNER_FIELD_CODES
    assert found["partner_field:other"] == 1
    assert found == Counter(
        name
        for one in failed
        for name in {
            f"partner:{one['code']}",
            *(
                f"partner_field:{code if code in PARTNER_FIELD_CODES else 'other'}"
                for code in (error["code"] for error in one["errors"])
            ),
        }
    )
    assert scene.application.client_id not in json.dumps(found)


def test_a_bulk_request_without_a_failure_counts_no_code(
    scene: Scene, codes: Callable[[], dict[str, int]]
) -> None:
    assert _bulk(scene, [scene.payload()]).json()["failed"] == []

    assert codes() == {}


def test_od26_a_refused_token_counts_no_code(
    codes: Callable[[], dict[str, int]],
) -> None:
    """Superusers see how often on the Security tab (#816). All staff may not,
    also not under ``other``."""
    refused = Client().post(MATCHES, headers={"Authorization": "Bearer made-up"})
    assert refused.json()["code"] == "unauthorized"
    response = Client().post(
        "/oauth/token/",
        {
            "grant_type": "client_credentials",
            "client_id": "made-up",
            "client_secret": "made-up",
        },
    )

    assert response.json()["error"] == "invalid_client"
    assert codes() == {}


def test_codes_that_cannot_be_read_do_not_change_the_answer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The matches are recorded by then, so a 500 would be wrong."""

    def fail(*args: Any) -> None:
        raise ValueError("robin.quillfeather")

    monkeypatch.setattr(request_counters, "setattr", fail, raising=False)
    response = _bulk(scene, [scene.payload(external_id="made-up-1"), _tie(scene)])

    assert response.status_code == 200
    assert len(response.json()["succeeded"]) == 1
    assert "The requests were not counted: ValueError" in caplog.text
    assert "quillfeather" not in caplog.text


def test_a_token_request_over_the_limit_counts_its_code(
    codes: Callable[[], dict[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It refuses the request and not the token, and has a ``code``."""
    monkeypatch.setattr(oauth_endpoint_throttle, "allow_request", lambda request: False)
    monkeypatch.setattr(oauth_endpoint_throttle, "wait", lambda: 1.0)

    response = Client().post("/oauth/token/")

    assert response.status_code == 429
    assert codes() == {"partner:throttled": 1}
