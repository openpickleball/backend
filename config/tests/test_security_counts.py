"""Counting what OPEN refuses, after the answer was sent (#816, ADR 0165).
Made-up data only."""

import logging
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from apps.outbound_http.client import RefusalReason
from config import counters, security_counts
from config.security_counts import OTHER, REASONS, Kind
from config.tests.counter_store import CounterStore

HOUR = 60 * 60
# 2026-03-09 11:00 UTC
ELEVEN = 1_773_054_000
KEY = f"open-counters:security:{ELEVEN}"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, float]]:
    now = {"at": ELEVEN + 1234.5}
    monkeypatch.setattr(security_counts, "_time", lambda: now["at"])
    security_counts.forget()
    yield now
    security_counts.forget()


def test_nothing_is_written_until_the_end(counter_store: CounterStore) -> None:
    security_counts.begin()
    security_counts.note(Kind.FAILED_SIGN_INS)
    security_counts.note(Kind.RATE_LIMITED, "login")
    security_counts.note(Kind.RATE_LIMITED, "login")

    assert counter_store.calls == 0
    security_counts.finish()

    assert counter_store.calls == 1
    assert counter_store.hashes == {
        KEY: {"failed_sign_ins": "1", "rate_limited:login": "2"}
    }


def test_nothing_noted_writes_nothing(counter_store: CounterStore) -> None:
    security_counts.begin()
    security_counts.finish()

    assert counter_store.calls == 0


def test_outside_a_request_a_note_is_written_at_once(
    counter_store: CounterStore,
) -> None:
    security_counts.note(Kind.OUTBOUND, "dns")

    assert counter_store.hashes == {KEY: {"outbound:dns": "1"}}


def test_a_buffer_that_was_never_written_does_not_leak(
    counter_store: CounterStore,
) -> None:
    security_counts.begin()
    security_counts.note(Kind.FAILED_SIGN_INS)
    security_counts.begin()
    security_counts.note(Kind.FAILED_SECOND_FACTORS)
    security_counts.finish()
    security_counts.finish()

    assert counter_store.hashes == {KEY: {"failed_second_factors": "1"}}


def test_each_thread_has_its_own_buffer(counter_store: CounterStore) -> None:
    def other_request() -> None:
        security_counts.begin()
        security_counts.note(Kind.OUTBOUND, "port")
        security_counts.finish()

    security_counts.begin()
    security_counts.note(Kind.FAILED_SIGN_INS)
    thread = threading.Thread(target=other_request)
    thread.start()
    thread.join()

    assert counter_store.hashes == {KEY: {"outbound:port": "1"}}
    security_counts.finish()
    assert counter_store.hashes[KEY]["failed_sign_ins"] == "1"


def test_od2_an_unknown_reason_counts_as_other(counter_store: CounterStore) -> None:
    security_counts.note(Kind.PARTNER_TOKENS, "someone@example.com")

    assert counter_store.hashes == {KEY: {"partner_tokens:other": "1"}}


def test_a_kind_without_reasons_never_stores_one(counter_store: CounterStore) -> None:
    security_counts.note(Kind.FAILED_SIGN_INS, "someone@example.com")

    assert counter_store.hashes == {KEY: {"failed_sign_ins": "1"}}


def test_od8_the_key_holds_only_the_hour(
    counter_store: CounterStore, clock: dict[str, float]
) -> None:
    """Neither the key nor the time it expires shows when somebody failed."""
    expires = set()
    for second in (0, 1, 1800.25, HOUR - 1):
        clock["at"] = ELEVEN + second
        security_counts.note(Kind.FAILED_SIGN_INS)
        expires.add(counter_store.expires[KEY])

    assert list(counter_store.hashes) == [KEY]
    assert expires == {ELEVEN + HOUR + counters.KEEP_SECONDS}


def test_od23_a_mark_is_a_field_of_the_same_hash(counter_store: CounterStore) -> None:
    security_counts.begin()
    security_counts.mark()
    security_counts.note(Kind.FAILED_SIGN_INS)
    security_counts.finish()

    assert security_counts.read_hour(ELEVEN) == {"ticks": 1, "failed_sign_ins": 1}
    assert security_counts.read_hour(ELEVEN + HOUR) == {}


def test_a_note_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise ValueError("someone@example.com")

    monkeypatch.setattr(counters, "write", broken)
    with caplog.at_level(logging.WARNING):
        security_counts.note(Kind.FAILED_SIGN_INS)
        security_counts.begin()
        security_counts.note(Kind.FAILED_SIGN_INS)
        security_counts.finish()

    messages = [record.getMessage() for record in caplog.records]
    assert messages == ["A refusal was not counted: ValueError"] * 2


def test_a_soft_time_limit_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    def limit(*args: Any, **kwargs: Any) -> None:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(counters, "write", limit)
    security_counts.begin()
    security_counts.note(Kind.FAILED_SIGN_INS)

    with pytest.raises(SoftTimeLimitExceeded):
        security_counts.finish()


def test_the_reasons_of_the_outbound_client_are_all_listed() -> None:
    assert set(REASONS[Kind.OUTBOUND]) == {*RefusalReason, OTHER}


def test_each_split_kind_ends_in_other() -> None:
    split = {kind: reasons for kind, reasons in REASONS.items() if reasons}

    assert set(split) == {
        Kind.RATE_LIMITED,
        Kind.PARTNER_TOKENS,
        Kind.TOKEN_EXCHANGES,
        Kind.OUTBOUND,
        Kind.ADMIN_VISITS,
    }
    for reasons in split.values():
        assert reasons[-1] == OTHER
        assert len(set(reasons)) == len(reasons)
