"""Nothing that a breached password check leaves in Valkey shows its time
(#820, ADR 0165, OD32). The time left of a key would: it starts again at each
write."""

from typing import Any

import pytest

from config import counters, service_calls
from config.service_calls import Result, Service

DAY_START = 1_766_966_400
DAY = 24 * 60 * 60


def _commands(
    monkeypatch: pytest.MonkeyPatch, service: Service, result: Result, at: float
) -> list[tuple[Any, ...]]:
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(service_calls, "_time", lambda: at)
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    monkeypatch.setattr(
        counters, "write", lambda commands, **kwargs: sent.extend(commands)
    )
    service_calls.record(service, result, 0.3)
    return sent


@pytest.mark.parametrize("result", Result)
def test_od32_a_password_check_leaves_only_its_day(
    monkeypatch: pytest.MonkeyPatch, result: Result
) -> None:
    early = _commands(monkeypatch, Service.PASSWORDS, result, DAY_START)
    late = _commands(monkeypatch, Service.PASSWORDS, result, DAY_START + DAY - 1)

    assert early == late
    # A time to live counts from now, a time of expiry does not.
    assert [command for command in early if "EXPIRE" in command[0]] == [
        ("EXPIREAT", early[0][1], DAY_START + 30 * DAY)
    ]


def test_od32_a_password_check_shares_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another service's write would show the time in the same key."""
    own = _commands(monkeypatch, Service.PASSWORDS, Result.SUCCESS, DAY_START)
    others = _commands(monkeypatch, Service.EMAIL, Result.SUCCESS, DAY_START)

    assert not {command[1] for command in own} & {command[1] for command in others}
