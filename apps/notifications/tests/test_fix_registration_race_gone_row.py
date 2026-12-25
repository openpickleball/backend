"""A registration that loses an insert race to a row that is gone at once
still registers (#369, ADR 0075).

Two registrations of one browser can race on its endpoint hash. When
the other one's row is deleted again before this one reads it (a sign-out
or a 410 in between), the registration inserts its own row instead of
failing with a 500. Made-up endpoints only.
"""

from typing import Any
from unittest import mock

import pytest
from django.db import IntegrityError

from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import PushSubscription
from apps.notifications.subscriptions import register
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-raced"


def test_a_lost_race_to_a_deleted_row_inserts_its_own() -> None:
    account = UserFactory.create()
    original = PushSubscription.objects.create
    calls: list[int] = []

    def lose_the_first_insert(**values: Any) -> PushSubscription:
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("made up")
        return original(**values)

    keys = _receiver_keys()
    with mock.patch.object(
        PushSubscription.objects, "create", side_effect=lose_the_first_insert
    ):
        row = register(
            account,
            endpoint=ENDPOINT,
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key=None,
        )

    assert PushSubscription.objects.get().pk == row.pk
    assert row.account_id == account.pk
