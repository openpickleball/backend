"""An alert whose claim worked but lost its reply still goes out, once (#955).

Valkey can make the claim and answer too late. Without another try by the
process that holds it, the whole day or month would send nothing. Made-up values
only.
"""

from datetime import date
from typing import Any

import pytest
import requests
import sentry_sdk
from anymail.exceptions import AnymailRequestsAPIError
from django.core.mail import EmailMessage

from apps.emails import budget, provider_limits
from config import counters
from config.tests.counter_store import CounterStore, wait_for_the_helper
from config.tests.sentry_client import items

pytestmark = pytest.mark.usefixtures("sentry_on")


@pytest.fixture(autouse=True)
def clock(settings: Any, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    settings.EMAIL_DAILY_BUDGET = 100
    settings.EMAIL_MONTHLY_BUDGET = 10
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    monkeypatch.setattr(budget, "_today", lambda: date(2026, 12, 30))
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    return now


def _failure(
    status: int, body: bytes, used: str | None = None
) -> AnymailRequestsAPIError:
    response = requests.Response()
    response.status_code = status
    response._content = body
    if used is not None:
        response.headers["x-resend-monthly-quota"] = used
    return AnymailRequestsAPIError("made up", response=response)


def _kinds() -> list[str]:
    sentry_sdk.flush()
    return [event["tags"]["limit_alert"] for event in items("event")]


# Neither counts an accepted email, so its only write is the claim.
@pytest.mark.parametrize(
    ("failure", "kinds"),
    [
        (_failure(429, b'{"name": "daily_quota_exceeded"}'), ["refused-daily"]),
        (_failure(500, b"{}", used="10"), ["monthly-warning", "monthly-reached"]),
    ],
    ids=["refusal", "month"],
)
def test_a_claim_that_lost_its_reply_is_told_at_a_later_try(
    counter_store: CounterStore,
    clock: list[float],
    failure: Exception,
    kinds: list[str],
) -> None:
    counter_store.lost_replies = 1
    provider_limits.note_send(EmailMessage(), failure)
    assert counter_store.hashes, "The claim was made."
    assert _kinds() == []

    wait_for_the_helper()
    clock[0] += counters.PAUSE_SECONDS + 1
    for _ in range(3):
        provider_limits.note_send(EmailMessage(), failure)

    assert _kinds() == kinds
