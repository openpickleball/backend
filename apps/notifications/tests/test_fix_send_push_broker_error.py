"""A broker error for one device never stops the others (#369, ADR 0075).

``send_push`` queues one ``deliver_push`` per device. When the broker
refuses one, it logs the error's class only and goes on with the other
devices and Accounts. Made-up endpoints only.
"""

import logging
from unittest import mock

import pytest
from kombu.exceptions import OperationalError

from apps.accounts.tests.factories import UserFactory
from apps.matches.tests.factories import MatchFactory
from apps.notifications import tasks
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify
from apps.notifications.tests.test_push import ENDPOINT, Device

pytestmark = pytest.mark.django_db


def test_the_other_devices_are_still_queued(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="apps")
    first, second = UserFactory.create(), UserFactory.create()
    Device(f"{ENDPOINT}-1").subscribe(first)
    Device(f"{ENDPOINT}-2").subscribe(first)
    Device(f"{ENDPOINT}-3").subscribe(second)
    ids = [
        *notify(first, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()]),
        *notify(second, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()]),
    ]

    with mock.patch.object(
        tasks.deliver_push,
        "delay",
        side_effect=[OperationalError("vexmoor detail"), None, None],
    ) as delay:
        tasks.send_push(ids)

    assert delay.call_count == 3
    assert "OperationalError" in caplog.text
    assert "vexmoor" not in caplog.text
