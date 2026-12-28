"""No lookup in the Picture Report admin finds out a picture's version (#169,
ADR 0107). Made-up data only."""

import pytest
from django.contrib.auth.models import Permission
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.players.models import PictureReportReason
from apps.players.picture_reports import report_picture
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def test_a_lookup_on_the_version_is_refused(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    report = report_picture(
        player.pk,
        actor=PlayerFactory.create().account,
        reason=PictureReportReason.OTHER,
    )
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="players", codename="view_picturereport"
        )
    )
    client = Client()
    client.force_login(staff)
    url = reverse("admin:players_picturereport_changelist")
    first = report.picture_version[0]
    other = "0" if first != "0" else "1"

    found = {}
    for start in (first, other):
        response = client.get(url, {"picture_version__startswith": start})
        rows = response.context["cl"].result_list if response.status_code == 200 else []
        found[start] = (response.status_code, len(rows))

    assert found == {first: (400, 0), other: (400, 0)}
    # The other lookups work as before.
    assert client.get(url, {"pk__gt": "0"}).status_code == 200
