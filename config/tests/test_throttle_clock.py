"""Every test's throttle clock stands still, away from a window edge (#616).

A test that spends a request budget and expects the next request to be
refused would fail if a new window began between two of its requests. The
root conftest.py fixes the clock for every test.
"""

import time

from config.throttling import (
    MINUTE,
    AccountThrottle,
    FixedWindowThrottle,
    account_throttle,
)

# Seconds between the clock and the nearest minute edge. Every hour and
# day edge is a minute edge too.
CLEARANCE = 20
# Read when pytest imports this file, before any test's fixture replaces it.
REAL_TIMER = FixedWindowThrottle.timer


def test_the_throttle_clock_stands_still() -> None:
    first = account_throttle.timer()
    time.sleep(0.01)

    assert account_throttle.timer() == first
    assert AccountThrottle("made-later").timer() == first


def test_the_throttle_clock_is_away_from_a_minute_edge() -> None:
    second = account_throttle.timer() % MINUTE

    assert CLEARANCE <= second <= MINUTE - CLEARANCE


def test_outside_tests_a_throttle_reads_the_real_clock() -> None:
    assert REAL_TIMER is time.time
