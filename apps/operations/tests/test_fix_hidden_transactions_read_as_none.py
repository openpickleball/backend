"""The page said that no transaction was open while Postgres hid those of
another database user (#809). Made-up data only."""

import re

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from config import data_stores

pytestmark = pytest.mark.django_db

OWN = "OPEN's own connections only"


@pytest.mark.parametrize(
    ("hidden", "oldest", "expected"),
    [
        (0, 0, "none"),
        (0, 4.5, "4.5 s"),
        (3, 0, f"none, in {OWN}"),
        (3, 4.5, f"4.5 s, in {OWN}"),
    ],
)
def test_the_longest_transaction_says_what_it_does_not_cover(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    hidden: int,
    oldest: float,
    expected: str,
) -> None:
    found = data_stores.PostgresSessions(9, 1, 5, 0, hidden, oldest, 22)
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: found)
    client.force_login(UserFactory.create(is_staff=True))

    html = client.get(
        reverse("admin:operations_tab", args=["data-stores"])
    ).content.decode()

    row = re.search(r">Longest open transaction</th><td>([^<]*)</td>", html)
    assert row
    assert row.group(1).replace("&#x27;", "'") == expected
