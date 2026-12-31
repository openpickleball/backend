"""One Sentry event for each email limit that is near or used up (#955).

The Sentry client is the real one with OPEN's options, and its transport keeps
what it would send in memory. Made-up data only.
"""

import json
import logging
from typing import Any
from unittest import mock

import pytest
import sentry_sdk
from celery.exceptions import SoftTimeLimitExceeded
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from apps.emails import limit_alerts
from apps.emails.limit_alerts import LimitAlert
from config.celery import app as celery_app
from config.tests.sentry_client import everything_sent, items

TO = "robin.quillfeather@example.org"
SUBJECT = "Made up subject zq7"
AGENT = "MadeUpAgent/9.9"
DAY = "2026-12-30"
NUMBERS: dict[str, int | str] = {"used": 80, "limit": 100, "source": "open"}


def _send(kind: LimitAlert = LimitAlert.DAILY_WARNING, period: str = DAY) -> None:
    limit_alerts.send(
        kind, period=period, message="80 of 100 sends used.", numbers=NUMBERS
    )


def _events() -> list[dict[str, Any]]:
    sentry_sdk.flush()
    return items("event")


@pytest.mark.usefixtures("sentry_on")
def test_an_event_keeps_its_text_tag_numbers_and_fingerprint() -> None:
    _send()

    [event] = _events()
    assert event["level"] == "error"
    assert event["message"] == "80 of 100 sends used."
    assert event["tags"] == {"limit_alert": "daily-warning"}
    assert event["contexts"]["mail_limit"] == {**NUMBERS, "period": DAY}
    assert event["fingerprint"] == ["email-limit", "daily-warning", DAY]


@pytest.mark.usefixtures("sentry_on")
def test_both_refusals_of_a_day_are_one_issue() -> None:
    _send(LimitAlert.REFUSED_DAILY)
    _send(LimitAlert.REFUSED_MONTHLY)

    first, second = _events()
    assert first["fingerprint"] == ["email-limit", "refused", DAY]
    assert second["fingerprint"] == first["fingerprint"]
    assert first["tags"] == {"limit_alert": "refused-daily"}
    assert second["tags"] == {"limit_alert": "refused-monthly"}


@pytest.mark.usefixtures("sentry_on")
def test_a_new_period_is_a_new_issue() -> None:
    _send()
    _send(period="2026-12-31")

    first, second = _events()
    assert first["fingerprint"] != second["fingerprint"]


# What was going on when the event was sent stays out of it


traces: list[str] = []


def _surroundings() -> None:
    """What a request or a task may have left in Sentry's scopes."""
    traces.append(sentry_sdk.get_current_scope().get_trace_context()["trace_id"])
    sentry_sdk.set_tag("account", TO)
    sentry_sdk.set_context("made_up", {"subject": SUBJECT})
    sentry_sdk.set_extra("subject", SUBJECT)
    sentry_sdk.add_breadcrumb(message=SUBJECT)
    logging.getLogger("apps.emails").warning("Made up: %s", SUBJECT)


def _view(request: HttpRequest, code: str) -> HttpResponse:
    _surroundings()
    _send()
    return HttpResponse("made up")


urlpatterns = [path("made-up-page/<str:code>/", _view)]


@celery_app.task(name="apps.emails.tests.made_up_alert_task")
def made_up_alert_task(argument: str) -> None:
    _surroundings()
    _send()


def _assert_bare(event: dict[str, Any]) -> None:
    assert not event.get("breadcrumbs", {}).get("values")
    # A stack trace would name the view or the task.
    assert not event.get("threads", {}).get("values")
    for name in ("request", "transaction", "user", "exception"):
        assert not event.get(name), name
    assert set(event["contexts"]) <= {"mail_limit", "runtime", "trace"}
    assert event["contexts"]["trace"]["trace_id"] != traces[-1]
    assert set(event["tags"]) == {"limit_alert"}
    assert set(event.get("extra", {})) <= {"sys.argv"}
    sent = json.dumps(event)
    for private in (TO, SUBJECT, AGENT, "made-up-page", "P-MADE-UPZ", "alert_task"):
        assert private not in sent


@pytest.mark.usefixtures("sentry_on")
@override_settings(ROOT_URLCONF=__name__)
def test_an_event_of_a_request_says_nothing_about_the_request() -> None:
    Client(headers={"User-Agent": AGENT}).get("/made-up-page/P-MADE-UPZ/")

    [event] = _events()
    _assert_bare(event)


@pytest.mark.usefixtures("sentry_on")
def test_an_event_of_a_task_says_nothing_about_the_task() -> None:
    made_up_alert_task.delay(TO)

    [event] = _events()
    _assert_bare(event)
    assert TO not in everything_sent()


@pytest.mark.usefixtures("sentry_on")
def test_the_scopes_of_the_caller_stay_as_they_were() -> None:
    isolation = sentry_sdk.get_isolation_scope()
    current = sentry_sdk.get_current_scope()

    _send()

    assert sentry_sdk.get_isolation_scope() is isolation
    assert sentry_sdk.get_current_scope() is current


# A failure of Sentry


def test_without_sentry_nothing_happens(caplog: pytest.LogCaptureFixture) -> None:
    _send()

    assert caplog.messages == []


def test_a_failure_of_sentry_is_logged_by_class_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with mock.patch.object(sentry_sdk, "capture_event", side_effect=OSError(TO)):
        _send()

    assert caplog.messages == ["An email limit alert was not sent (OSError)."]


def test_a_soft_time_limit_reaches_the_caller() -> None:
    """The caller decides what it still has to do."""
    with (
        mock.patch.object(
            sentry_sdk, "capture_event", side_effect=SoftTimeLimitExceeded
        ),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        _send()
