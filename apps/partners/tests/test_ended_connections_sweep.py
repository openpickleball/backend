"""The daily clean-up deletes what an ended AI assistant connection left
(issue #944, ADR 0191). Made-up data only."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import NoReturn

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.partners import tasks
from apps.partners.models import AssistantConnection, LinkConsent, PartnerApplication
from apps.partners.tests.assistant_flow import stored_tokens
from apps.partners.tests.factories import assistant_application, linking_application

pytestmark = pytest.mark.django_db

OVER = timedelta(days=90, minutes=1)
UNDER = timedelta(days=89, hours=23)


def _allowed(application: PartnerApplication, age: timedelta) -> datetime:
    """A connection and its consent, both ``age`` old."""
    allowed_at = timezone.now() - age
    account = UserFactory.create()
    stored_tokens(application, account=account, allowed_at=allowed_at)
    LinkConsent.objects.create(
        account=account,
        application=application,
        scope="players:read",
        first_granted_at=allowed_at,
        granted_at=allowed_at,
    )
    return allowed_at


def _sweep() -> None:
    tasks.clear_expired_tokens.delay().get()


def test_an_ended_connection_and_its_consent_are_deleted() -> None:
    ended, live = assistant_application(), assistant_application()
    _allowed(ended, OVER)
    kept = _allowed(live, UNDER)

    _sweep()

    assert [row.allowed_at for row in AssistantConnection.objects.all()] == [kept]
    assert [row.application_id for row in LinkConsent.objects.all()] == [live.pk]


def test_a_platforms_old_consent_stays() -> None:
    platform = linking_application()
    _allowed(platform, timedelta(days=900))

    _sweep()

    assert LinkConsent.objects.filter(application=platform).exists()


@pytest.mark.parametrize(
    "broken",
    [
        "delete_expired_api_tokens",
        "clear_expired",
        "delete_expired_link_requests",
        "delete_ended_connections",
        "delete_ended_assistant_consents",
    ],
)
def test_one_failed_step_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def fail() -> NoReturn:
        raise ValueError("made-up detail")

    ran: list[str] = []

    def record(name: str) -> Callable[[], None]:
        return lambda: ran.append(name)

    steps = {
        "delete_expired_api_tokens",
        "clear_expired",
        "delete_expired_link_requests",
        "delete_ended_connections",
        "delete_ended_assistant_consents",
    }
    for name in steps:
        monkeypatch.setattr(tasks, name, fail if name == broken else record(name))

    with pytest.raises(tasks.ClearTokensFailed) as error:
        _sweep()

    assert set(ran) == steps - {broken}
    assert "made-up detail" not in str(error.value)
