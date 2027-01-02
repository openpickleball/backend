"""The limits of an AI assistant's reads (issue #946, ADR 0159, ADR 0192):
for each player, over all of their assistants, apart from the app's own.
Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.cache import cache
from django.test import override_settings

from apps.partners.tests.assistant_reads import (
    MY_CODE,
    PATHS,
    V1,
    api_token,
    read,
    signed_in,
)
from apps.partners.tests.exchange_flow import player_account
from apps.partners.tests.factories import assistant_application
from apps.partners.throttles import AppOrAssistantThrottle, assistant_read_throttle
from apps.players.api import SearchThrottle, router
from config.tests.counter_store import CounterStore
from config.throttling import DAY

pytestmark = pytest.mark.django_db

SEARCH = V1 + "/players/search"
BY_NAME = SEARCH + "?q=sam"
BY_PLACE = SEARCH + "?region=Quillshire"
# Eight hours into a UTC day, on a minute boundary: far from either edge.
START = 20_833 * DAY + 8 * 3_600


def _search_throttles() -> tuple[SearchThrottle, SearchThrottle]:
    """The app's and the assistants' own search limits."""
    [operation] = router.path_operations["/search"].operations
    [throttle] = operation.throttle_objects
    assert isinstance(throttle, AppOrAssistantThrottle)
    app, extra = throttle.app, throttle.assistant[-1]
    assert isinstance(app, SearchThrottle)
    assert isinstance(extra, SearchThrottle)
    return app, extra


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """The clock of these limits, moved by hand: ``clock[0]`` is now."""
    now = [float(START)]
    for throttle in (assistant_read_throttle, *_search_throttles()):
        monkeypatch.setattr(throttle, "timer", lambda: now[0], raising=False)
    cache.clear()
    yield now
    cache.clear()


def _statuses(path: str, raw: str, count: int) -> list[int]:
    return [read(path, raw).status_code for _ in range(count)]


def test_the_limits_are_30_a_minute_and_1000_a_day() -> None:
    assert django_settings.API_ASSISTANT_THROTTLE_PER_MINUTE == 30
    assert django_settings.API_ASSISTANT_THROTTLE_PER_DAY == 1_000


def test_the_31st_read_in_a_minute_waits_for_the_next(clock: list[float]) -> None:
    clock[0] += 20
    raw = api_token()
    assert _statuses(MY_CODE, raw, 30) == [200] * 30

    refused = read(MY_CODE, raw)

    assert refused.status_code == 429
    assert refused.json()["code"] == "throttled"
    assert refused["Retry-After"] == "40"
    clock[0] += 40
    assert read(MY_CODE, raw).status_code == 200


@override_settings(API_ASSISTANT_THROTTLE_PER_DAY=2)
def test_a_full_day_waits_for_the_next_day() -> None:
    raw = api_token()
    assert _statuses(MY_CODE, raw, 3) == [200, 200, 429]

    assert read(MY_CODE, raw)["Retry-After"] == str(16 * 3_600)


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=7)
def test_every_listed_operation_counts_in_one_limit() -> None:
    account = player_account()
    raw = api_token(account)
    code = account.player.public_code
    paths = [path.format(code=code) for path in PATHS.values()]

    assert [read(path, raw).status_code for path in paths] == [200] * 7
    assert [read(path, raw).status_code for path in paths] == [429] * 7


@pytest.mark.parametrize("path", [MY_CODE, BY_NAME])
@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=2)
def test_an_assistant_at_its_limit_leaves_the_app_alone(path: str) -> None:
    account = player_account()
    assert _statuses(path, api_token(account), 3) == [200, 200, 429]

    app = signed_in(account)
    assert [app.get(path).status_code for _ in range(5)] == [200] * 5


@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=2)
def test_the_app_at_its_limit_leaves_the_assistant_alone() -> None:
    account = player_account()
    app = signed_in(account)
    assert [app.get(MY_CODE).status_code for _ in range(3)] == [200, 200, 429]

    assert _statuses(MY_CODE, api_token(account), 5) == [200] * 5


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1_000)
@pytest.mark.parametrize("assistant_first", [True, False])
def test_search_has_its_lower_limit_for_each_side(assistant_first: bool) -> None:
    account = player_account()
    raw, app = api_token(account), signed_in(account)

    def by_token() -> Any:
        return read(BY_NAME, raw)

    def by_app() -> Any:
        return app.get(BY_NAME)

    first, second = (by_token, by_app) if assistant_first else (by_app, by_token)
    assert [first().status_code for _ in range(31)] == [200] * 30 + [429]
    assert first()["Retry-After"] == "60"

    assert [second().status_code for _ in range(31)] == [200] * 30 + [429]
    # Search's own limit: the player's other reads still work.
    assert read(MY_CODE, raw).status_code == 200


@override_settings(
    API_ASSISTANT_THROTTLE_PER_MINUTE=1_000, API_ASSISTANT_THROTTLE_PER_DAY=1_000
)
def test_an_assistant_has_100_searches_a_day_with_a_region(clock: list[float]) -> None:
    account = player_account()
    raw = api_token(account)
    for _ in range(4):
        assert set(_statuses(BY_PLACE, raw, 25)) == {200}
        clock[0] += 60

    assert read(BY_PLACE, raw).status_code == 429
    assert read(BY_NAME, raw).status_code == 200
    assert signed_in(account).get(BY_PLACE).status_code == 200


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=32)
def test_a_search_over_its_own_limit_still_counts_as_a_read() -> None:
    raw = api_token()
    assert _statuses(BY_NAME, raw, 30) == [200] * 30
    assert _statuses(BY_NAME, raw, 1) == [429]
    assert _statuses(MY_CODE, raw, 2) == [200, 429]


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=2)
def test_two_assistants_of_one_player_share_the_limit() -> None:
    account = player_account()
    one = api_token(account, assistant_application())
    other = api_token(account, assistant_application())
    assert one != other
    assert read(MY_CODE, one).status_code == 200
    assert read(MY_CODE, other).status_code == 200

    assert read(MY_CODE, one).status_code == 429
    assert read(MY_CODE, other).status_code == 429


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1)
def test_two_players_of_one_assistant_do_not_share_it() -> None:
    application = assistant_application()
    one = api_token(player_account(), application)
    other = api_token(player_account(), application)
    assert _statuses(MY_CODE, one, 2) == [200, 429]

    assert read(MY_CODE, other).status_code == 200


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1)
def test_a_new_token_gives_no_new_limit() -> None:
    account = player_account()
    assert read(MY_CODE, api_token(account)).status_code == 200

    assert read(MY_CODE, api_token(account)).status_code == 429


@override_settings(
    API_ASSISTANT_THROTTLE_PER_MINUTE=1, API_ACCOUNT_THROTTLE_PER_MINUTE=1
)
def test_a_refused_token_uses_up_nothing() -> None:
    account = player_account()
    raw = api_token(account)
    assert _statuses(MY_CODE, f"{raw}x", 3) == [401] * 3

    assert read(MY_CODE, raw).status_code == 200


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1)
def test_a_session_beside_a_token_counts_as_the_app() -> None:
    account = player_account()
    raw = api_token(account)
    app = signed_in(account)
    headers = {"Authorization": f"Bearer {raw}"}
    assert [app.get(MY_CODE, headers=headers).status_code for _ in range(3)] == [
        200,
        200,
        200,
    ]

    assert read(MY_CODE, raw).status_code == 200


@override_settings(API_ASSISTANT_THROTTLE_PER_MINUTE=1)
def test_a_refusal_is_counted_under_the_assistants_name(
    counter_store: CounterStore,
) -> None:
    raw = api_token()
    read(MY_CODE, raw)
    counter_store.hashes.clear()

    assert read(MY_CODE, raw).status_code == 429

    assert counter_store.refusals() == {"rate_limited:assistant_reads": 1}
