"""The throttle of a read that an AI assistant may make too (issue #946, ADR
0192): one throttle that counts the app and the assistants apart, and keeps
nothing about a request but in a ``threading.local``. Made-up data only.
"""

import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.cache import cache
from django.test import override_settings

from apps.partners.auth import is_assistant_request, mark_assistant_request
from apps.partners.throttles import AppOrAssistantThrottle, assistant_read_throttle
from config.throttling import DAY, MINUTE, FixedWindowThrottle, Windows, account_bucket

# Eight hours into a UTC day, on a minute boundary: far from either edge.
START = 20_833 * DAY + 8 * 3_600


class _Made(FixedWindowThrottle):
    """A made-up throttle of one request a day, on a clock that stands."""

    timer = staticmethod(lambda: float(START))

    def bucket(self, request: Any) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", 1, DAY),)


@pytest.fixture(autouse=True)
def _clear_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(assistant_read_throttle, "timer", lambda: float(START))
    cache.clear()
    yield
    cache.clear()


def _request(pk: int = 4_101, *, assistant: bool) -> Any:
    request: Any = SimpleNamespace(auth=SimpleNamespace(pk=pk), META={}, GET={})
    if assistant:
        mark_assistant_request(request)
    return request


def test_only_a_marked_request_is_an_assistants() -> None:
    assert is_assistant_request(_request(assistant=True))
    assert not is_assistant_request(_request(assistant=False))


@override_settings(
    API_ASSISTANT_THROTTLE_PER_MINUTE=7, API_ASSISTANT_THROTTLE_PER_DAY=70
)
def test_the_assistants_windows_come_from_the_settings() -> None:
    assert assistant_read_throttle.limits() == (
        ("minute", 7, MINUTE),
        ("day", 70, DAY),
    )


@pytest.mark.parametrize("first", [True, False])
def test_neither_side_uses_up_the_others_limit(first: bool) -> None:
    with override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1):
        throttle = AppOrAssistantThrottle(_Made("made-up-app"))
        assert throttle.allow_request(_request(assistant=first))
        assert not throttle.allow_request(_request(assistant=first))

        assert throttle.allow_request(_request(assistant=not first))


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1)
def test_every_listed_read_shares_the_assistants_limit() -> None:
    one = AppOrAssistantThrottle(_Made("made-up-app"))
    other = AppOrAssistantThrottle(_Made("made-up-other"))
    assert one.allow_request(_request(assistant=True))

    assert not other.allow_request(_request(assistant=True))
    assert other.allow_request(_request(4_102, assistant=True))


def test_wait_is_that_of_the_throttle_that_refused() -> None:
    throttle = AppOrAssistantThrottle(
        _Made("made-up-app"), assistant_extra=_Made("made-up-extra")
    )
    assert throttle.allow_request(_request(assistant=True))
    assert throttle.wait() is None

    assert not throttle.allow_request(_request(assistant=True))
    # The extra one's day, not the shared limit's minute.
    assert throttle.wait() == 16 * 3_600

    with override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1):
        assert not throttle.allow_request(_request(assistant=True))
    assert throttle.wait() == MINUTE

    assert throttle.allow_request(_request(assistant=False))
    assert throttle.wait() is None


def test_a_refusal_in_another_thread_does_not_change_the_wait() -> None:
    throttle = AppOrAssistantThrottle(_Made("made-up-app"))
    assert throttle.allow_request(_request(assistant=False))
    assert not throttle.allow_request(_request(assistant=False))
    other: list[float | None] = []

    def allowed_there() -> None:
        assert throttle.allow_request(_request(4_102, assistant=True))
        other.append(throttle.wait())

    thread = threading.Thread(target=allowed_there)
    thread.start()
    thread.join()

    assert other == [None]
    assert throttle.wait() == 16 * 3_600
