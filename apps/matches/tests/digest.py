"""Run the match notice digest in tests (#37, ADR 0127). Test setup only.

A notice callback stores digest entries; the hourly digest task sends
them. ``run_digests`` runs the task's work once and then the on_commit
callbacks it registered (a test transaction never commits), so the
digest emails reach ``mail.outbox``.

``flush_digests_after_notices`` is what the root ``conftest.py``'s
autouse fixture uses: it makes each public notice function run the
digest right after it, so tests written for the per-notice emails keep
reading them from ``mail.outbox``. Tests of the digest itself (marked
``digest_waits``) see the entries wait for the task.
"""

from collections.abc import Callable, Iterable
from functools import wraps
from typing import Any

import pytest
from django.test import TestCase

from apps.matches import digest, notices

# The public entry points of apps.matches.notices that store entries.
NOTICE_FUNCTIONS = (
    "send_dispute_notices",
    "send_hold_notices",
    "send_void_notice",
    "send_void_dispute_notices",
    "send_recorded_notice",
    "send_trial_notice",
    "send_batch_notices",
    "send_release_notices",
    "send_bulk_void_notices",
)


def run_digests() -> digest.DigestRun:
    """Run the digest once, with its on_commit callbacks."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        return digest.send_notice_digests()


def run_hold_notices(callbacks: Iterable[Callable[[], Any]]) -> None:
    """Run those of a change's on_commit callbacks that send hold notices,
    and none of its other notices."""
    for callback in callbacks:
        if getattr(callback, "func", None) is notices.send_hold_notices:
            callback()


def _flushing(function: Callable[..., int]) -> Callable[..., int]:
    @wraps(function)
    def run(*args: Any, **kwargs: Any) -> int:
        try:
            return function(*args, **kwargs)
        finally:
            run_digests()

    return run


def flush_digests_after_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the digest after every notice function, for this test."""
    for name in NOTICE_FUNCTIONS:
        monkeypatch.setattr(notices, name, _flushing(getattr(notices, name)))
