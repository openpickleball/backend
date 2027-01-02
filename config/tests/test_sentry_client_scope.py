"""A test's Sentry client starts with nothing that an earlier test left in the
worker's scopes (#956): a breadcrumb, a transaction's name, or the request that
sentry-sdk's Django integration holds until it is freed. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
import sentry_sdk

from config.tests import test_sentry_logs_change_nothing_else as compared
from config.tests.sentry_client import captured_sentry, items


@pytest.fixture
def leftovers() -> Iterator[None]:
    """What an earlier test can leave in the scopes, for one test only."""
    with sentry_sdk.isolation_scope() as scope:
        requests: list[dict[str, Any]] = [{}]

        def add_request(event: Any, hint: Any) -> Any:
            # As with a request that is freed after the first event.
            if requests:
                event["request"] = requests.pop()
            return event

        scope.add_event_processor(add_request)
        scope.set_transaction_name("/zq-left/")
        scope.set_tag("left", "zq-left")
        scope._breadcrumbs.append({"message": "zq-left", "timestamp": "0"})
        sentry_sdk.get_current_scope().set_tag("left-current", "zq-left")
        yield


def test_an_event_holds_nothing_of_an_earlier_test(
    leftovers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    with captured_sentry(monkeypatch):
        sentry_sdk.capture_message("made-up message")
        sentry_sdk.get_client().flush()
        (event,) = items("event")

    # Not the whole event: its stack trace quotes this file.
    for name in ("transaction", "tags", "request"):
        assert not event.get(name)
    assert "zq-left" not in str(event.get("breadcrumbs"))


def test_the_client_leaves_nothing_in_the_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolation = sentry_sdk.get_isolation_scope()
    current = sentry_sdk.get_current_scope()

    with captured_sentry(monkeypatch):
        sentry_sdk.set_tag("made-up", "tag")
        sentry_sdk.add_breadcrumb(message="made-up breadcrumb")

    assert sentry_sdk.get_isolation_scope() is isolation
    assert sentry_sdk.get_current_scope() is current
    assert "made-up" not in isolation._tags
    assert "made-up breadcrumb" not in str(isolation._breadcrumbs)


def test_the_comparison_with_logs_on_and_off_ignores_leftovers(
    leftovers: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    compared.test_lines_events_and_breadcrumbs_are_the_same_with_logs_on_and_off(
        monkeypatch, capsys
    )
