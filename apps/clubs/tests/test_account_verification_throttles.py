"""The per-Account limits on verification requests and check runs (#889).

Each is counted right after its per-Organizer limit, under a key of its
own, since an Account's row id can equal an Organizer's. Made-up data only.
"""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.http import HttpRequest
from ninja.errors import Throttled

from apps.clubs.api import (
    AccountVerificationCheckThrottle,
    AccountVerificationRequestThrottle,
    OrganizerVerificationCheckThrottle,
    OrganizerVerificationRequestThrottle,
    _count,
)
from config.throttling import FixedWindowThrottle

SAME_ID = 7
OTHER_ID = 8
PAIRS = [
    (OrganizerVerificationRequestThrottle, AccountVerificationRequestThrottle),
    (OrganizerVerificationCheckThrottle, AccountVerificationCheckThrottle),
]


@pytest.fixture(autouse=True)
def _limits(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    """One per Organizer, two per Account, and a stopped clock."""
    settings.API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY = 1
    settings.API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR = 1
    settings.ORGANIZER_CREATE_LIMIT_PER_ACCOUNT = 2
    cache.clear()
    monkeypatch.setattr(
        FixedWindowThrottle, "timer", staticmethod(lambda: 1_800_000_000.0)
    )
    yield
    cache.clear()


def _by(account_id: int) -> HttpRequest:
    return cast(HttpRequest, SimpleNamespace(auth=SimpleNamespace(pk=account_id)))


@pytest.mark.parametrize(("organizer", "account"), PAIRS)
def test_an_account_and_an_organizer_with_one_id_share_no_count(
    organizer: Any, account: Any
) -> None:
    _count(_by(SAME_ID), organizer(1), account())

    # The first count of Organizer 7, whose limit is one.
    _count(_by(OTHER_ID), organizer(SAME_ID), account())


@pytest.mark.parametrize(("organizer", "account"), PAIRS)
def test_what_the_organizer_limit_refuses_spends_no_account_budget(
    organizer: Any, account: Any
) -> None:
    _count(_by(SAME_ID), organizer(1), account())
    for _ in range(3):
        with pytest.raises(Throttled):
            _count(_by(SAME_ID), organizer(1), account())

    _count(_by(SAME_ID), organizer(2), account())
    with pytest.raises(Throttled):
        _count(_by(SAME_ID), organizer(3), account())


@pytest.mark.parametrize(("organizer", "account"), PAIRS)
def test_the_account_limit_is_each_accounts_own(organizer: Any, account: Any) -> None:
    for organizer_id in (1, 2):
        _count(_by(SAME_ID), organizer(organizer_id), account())

    _count(_by(OTHER_ID), organizer(3), account())
