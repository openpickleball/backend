"""A monthly budget that is raised in mid-month alerts at its new limit (#955).

Made-up values only."""

from datetime import date
from typing import Any

import pytest
import requests
import sentry_sdk
from anymail.exceptions import AnymailRequestsAPIError
from django.core.mail import EmailMessage

from apps.emails import budget, provider_limits
from config.tests.sentry_client import items


def _provider_counts(used: int) -> None:
    response = requests.Response()
    response.status_code = 500
    response._content = b"{}"
    response.headers["x-resend-monthly-quota"] = str(used)
    failure = AnymailRequestsAPIError("made up", response=response)
    provider_limits.note_send(EmailMessage(), failure)


@pytest.mark.usefixtures("sentry_on")
def test_a_raised_budget_alerts_again_in_the_same_month(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(budget, "_today", lambda: date(2026, 12, 30))
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    settings.EMAIL_MONTHLY_BUDGET = 3000
    for used in (2400, 3000, 3001):
        _provider_counts(used)

    settings.EMAIL_MONTHLY_BUDGET = 50_000
    for used in (3002, 39_999, 40_000, 40_001, 50_000, 50_001):
        _provider_counts(used)

    sentry_sdk.flush()
    events = items("event")
    assert [
        (event["tags"]["limit_alert"], event["contexts"]["mail_limit"]["used"])
        for event in events
    ] == [
        ("monthly-warning", 2400),
        ("monthly-reached", 3000),
        ("monthly-warning", 40_000),
        ("monthly-reached", 50_000),
    ]
    # Each is a Sentry issue of its own, or its alert rule would stay silent.
    assert len({tuple(event["fingerprint"]) for event in events}) == 4
