"""The player search throttle counts correctly (issue #191 review).

A request the minute limit refuses must not use up the day limit, every
request must be counted even when two from one Account interleave, and a
throttle shared by every request must keep no request's state on itself.
A search with a region also counts toward its own day window (issue #384).
Made-up data only.
"""

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.partners.throttles import AppOrAssistantThrottle
from apps.players.api import router

pytestmark = pytest.mark.django_db

SEARCH = "/api/v1/players/search"
MINUTE_LIMIT = 30
DAY_LIMIT = 300
PLACE_DAY_LIMIT = 100
PLACE = {"region": "Quillshire", "q": "sam"}
DAY = 86_400
# Eight hours into a UTC day, on a minute boundary: far from either edge.
START = 20_833 * DAY + 8 * 3_600


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _throttles() -> list[Any]:
    """The throttles the served search operation checks for the app's session.
    An AI assistant's are in ``test_assistant_reads_limits.py`` (#946)."""
    (operation,) = router.path_operations["/search"].operations
    (throttle,) = operation.throttle_objects
    assert isinstance(throttle, AppOrAssistantThrottle)
    return [throttle.app]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Every search throttle's clock, moved by hand: ``clock[0]`` is now."""
    now = [float(START)]
    for throttle in _throttles():
        monkeypatch.setattr(throttle, "timer", lambda: now[0], raising=False)
    return now


def _allowed(request: Any) -> bool:
    """Run the throttles as ninja does: every one is asked."""
    results = [throttle.allow_request(request) for throttle in _throttles()]
    return all(results)


def _request(pk: int) -> Any:
    return SimpleNamespace(auth=SimpleNamespace(pk=pk), META={}, GET={})


def test_minute_refused_burst_does_not_use_up_the_day_limit(
    clock: list[float],
) -> None:
    client = Client()
    client.force_login(UserFactory.create())
    for _ in range(MINUTE_LIMIT):
        assert client.get(SEARCH, {"q": "sam"}).status_code == 200
    for _ in range(DAY_LIMIT - MINUTE_LIMIT):
        assert client.get(SEARCH, {"q": "sam"}).status_code == 429

    clock[0] += 61

    assert client.get(SEARCH, {"q": "sam"}).status_code == 200


class _Interleaving:
    """A cache proxy that runs another request inside the first cache call.

    The nested request runs after the real call returns and before its
    result reaches the throttle, as a request on another worker would.
    """

    def __init__(self, real: Any, state: dict[str, Any]) -> None:
        self._real = real
        self._state = state

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._real, name)
        if not callable(attribute):
            return attribute

        def call(*args: Any, **kwargs: Any) -> Any:
            result = attribute(*args, **kwargs)
            if not self._state["done"]:
                self._state["done"] = True
                nested: Callable[[], bool] = self._state["nested"]
                assert nested()
            return result

        return call


def test_interleaved_requests_are_each_counted(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(4_101)
    state: dict[str, Any] = {"done": False, "nested": lambda: _allowed(request)}
    for throttle in _throttles():
        monkeypatch.setattr(throttle, "cache", _Interleaving(throttle.cache, state))

    assert _allowed(request)
    assert state["done"]
    monkeypatch.undo()
    for throttle in _throttles():
        monkeypatch.setattr(throttle, "timer", lambda: clock[0], raising=False)

    # Two counted so far: 28 more fill the minute, and the next is refused.
    for _ in range(MINUTE_LIMIT - 2):
        assert _allowed(request)
    assert not _allowed(request)


def test_allow_request_keeps_no_request_state_on_the_throttle(
    clock: list[float],
) -> None:
    before = [dict(vars(throttle)) for throttle in _throttles()]

    for pk in (4_201, 4_202):
        _allowed(_request(pk))

    assert [dict(vars(throttle)) for throttle in _throttles()] == before


# The place window: searches with a region (issue #384).


@pytest.fixture
def account() -> Any:
    return UserFactory.create()


@pytest.fixture
def client(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _count(name: str, account: Any, period: int = DAY) -> Any:
    return cache.get(f"throttle:player_search:{name}:{account.pk}:{START // period}")


def _use_up_the_place_limit(client: Client, clock: list[float]) -> None:
    """Send 100 place searches, a minute's worth at a time."""
    for number in range(PLACE_DAY_LIMIT):
        if number and number % MINUTE_LIMIT == 0:
            clock[0] += 60
        assert client.get(SEARCH, PLACE).status_code == 200
    clock[0] += 60


def test_the_101st_place_search_in_a_day_gets_429(
    client: Client, clock: list[float]
) -> None:
    _use_up_the_place_limit(client, clock)

    response = client.get(SEARCH, PLACE)

    assert response.status_code == 429
    assert response.json()["code"] == "throttled"
    # The rest of the UTC day: it was 08:00, and four minutes have passed.
    assert int(response["Retry-After"]) == 16 * 3_600 - 4 * 60


def test_a_used_up_place_limit_does_not_stop_a_name_search(
    client: Client, clock: list[float]
) -> None:
    _use_up_the_place_limit(client, clock)
    assert client.get(SEARCH, PLACE).status_code == 429

    assert client.get(SEARCH, {"q": "sam"}).status_code == 200


def test_the_place_limit_resets_the_next_utc_day(
    client: Client, clock: list[float]
) -> None:
    _use_up_the_place_limit(client, clock)
    clock[0] = START + 16 * 3_600

    assert client.get(SEARCH, PLACE).status_code == 200


def test_a_place_search_counts_in_every_window(
    client: Client, account: Any, clock: list[float]
) -> None:
    client.get(SEARCH, PLACE)
    client.get(SEARCH, {"q": "sam"})

    assert _count("minute", account, 60) == 2
    assert _count("place_day", account) == 1
    assert _count("day", account) == 2


def test_a_place_refused_search_does_not_use_up_the_day(
    client: Client, account: Any, clock: list[float]
) -> None:
    _use_up_the_place_limit(client, clock)
    for _ in range(5):
        assert client.get(SEARCH, PLACE).status_code == 429

    assert _count("day", account) == PLACE_DAY_LIMIT


def test_a_minute_refused_search_does_not_use_up_the_place_limit(
    client: Client, account: Any, clock: list[float]
) -> None:
    for _ in range(MINUTE_LIMIT + 5):
        client.get(SEARCH, PLACE)

    assert _count("place_day", account) == MINUTE_LIMIT


@pytest.mark.parametrize(
    "query", ["region=", "region=Quillshire&region=Vandermark", "region=a%00b"]
)
def test_a_blank_repeated_or_refused_region_still_counts(
    client: Client, account: Any, clock: list[float], query: str
) -> None:
    client.get(f"{SEARCH}?{query}")

    assert _count("place_day", account) == 1


def test_a_city_with_no_region_does_not_count_as_a_place_search(
    client: Client, account: Any, clock: list[float]
) -> None:
    client.get(SEARCH, {"q": "sam", "city": "Marrowby"})

    assert _count("place_day", account) is None
    assert _count("day", account) == 1
