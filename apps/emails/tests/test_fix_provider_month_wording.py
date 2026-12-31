"""An alert with the provider's own number does not say that the emails went out
in the UTC month (#955). The provider does not document when its month starts, so
on the 1st its number can still be that of the month before. Made-up values only.
"""

from datetime import date
from typing import Any

import pytest
import requests
import sentry_sdk
from anymail.exceptions import AnymailRequestsAPIError
from django.core.mail import EmailMessage

from apps.emails import budget, provider_limits
from config.tests.sentry_client import items


@pytest.mark.usefixtures("sentry_on")
def test_the_providers_number_is_not_said_to_be_of_the_utc_month(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(budget, "_today", lambda: date(2027, 1, 1))
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    settings.EMAIL_MONTHLY_BUDGET = 3000

    for used in ("2901", "3000"):
        response = requests.Response()
        response.status_code = 500
        response._content = b"{}"
        response.headers["x-resend-monthly-quota"] = used
        failure = AnymailRequestsAPIError("made up", response=response)
        provider_limits.note_send(EmailMessage(), failure)

    sentry_sdk.flush()
    assert [event["message"] for event in items("event")] == [
        "Email: the provider counts 2901 of 3000 monthly sends (seen in 2027-01, UTC).",
        "Email: the monthly limit is reached. The provider counts 3000 of 3000 monthly "
        "sends (seen in 2027-01, UTC). OPEN still tries to send every email, but the "
        "provider may refuse it.",
    ]
