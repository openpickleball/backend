"""An input over the time limit always fails its fuzz target (#401).

libFuzzer looks at the time only every few seconds, so it can miss an
input that ends between two looks. OPEN times each input itself. These
tests use a short limit and made-up targets.
"""

import time

import pytest

from fuzz.limits import run_input
from fuzz.targets import Reader


class NoData:
    """A reader these targets never read."""

    def ConsumeIntInRange(self, low: int, high: int, /) -> int:
        return low

    def ConsumeUnicode(self, count: int, /) -> str:
        return ""

    def ConsumeBytes(self, count: int, /) -> bytes:
        return b""

    def ConsumeFloat(self) -> float:
        return 0.0


def _build(reader: Reader) -> str:
    return "made-up"


def _work(seconds: float) -> None:
    end = time.process_time() + seconds
    while time.process_time() < end:
        pass


def _slow_build(reader: Reader) -> str:
    _work(0.3)
    return "made-up"


def test_a_slow_check_fails_even_though_it_ends() -> None:
    with pytest.raises(AssertionError, match="too long"):
        run_input(_build, lambda value: _work(0.3), NoData(), 0.1)


def test_a_slow_build_fails_even_though_it_ends() -> None:
    with pytest.raises(AssertionError, match="too long"):
        run_input(_slow_build, lambda value: None, NoData(), 0.1)


def test_an_input_within_the_limit_passes() -> None:
    checked: list[str] = []

    run_input(_build, checked.append, NoData(), 5)

    assert checked == ["made-up"]


def test_waiting_for_a_busy_machine_does_not_count() -> None:
    run_input(_build, lambda value: time.sleep(0.3), NoData(), 0.1)


def test_an_error_the_target_raises_is_the_one_reported() -> None:
    def fail(value: str) -> None:
        _work(0.3)
        raise ValueError(value)

    with pytest.raises(ValueError, match="made-up"):
        run_input(_build, fail, NoData(), 0.1)
