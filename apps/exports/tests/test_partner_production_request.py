"""The data export lists an application's open production access request
(#430). Made-up data only."""

import json
from typing import Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.partners.tests.factories import PartnerApplicationFactory, open_request

pytestmark = pytest.mark.django_db


def _entry(account: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(build_export(account).model_dump_json())
    (entry,) = data["partner_applications"]
    return dict(entry)


def test_no_open_request_is_exported_as_null() -> None:
    owner = UserFactory.create()
    PartnerApplicationFactory.create(user=owner)

    assert _entry(owner)["production_requested_at"] is None


def test_an_open_request_is_exported() -> None:
    owner = UserFactory.create()
    open_request(PartnerApplicationFactory.create(user=owner))

    assert _entry(owner)["production_requested_at"] is not None
