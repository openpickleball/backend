"""A closed Picture Report removes nothing (#169 review): the service
refuses it, and the admin's removal actions act on open reports only.
Made-up data only; Pillow makes every image."""

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import close_report, report_picture
from apps.players.pictures import moderator_remove_picture, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _closed_report(moderator: User) -> tuple[Player, PictureReport]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    assert close_report(report, actor=moderator, reason="Made-up: not a problem.")
    return player, report


def test_the_service_refuses_a_closed_report(pictures_on: InMemoryStorage) -> None:
    moderator = _moderator()
    player, report = _closed_report(moderator)
    key = Player.objects.get(pk=player.pk).picture_key

    with pytest.raises(ValueError):  # noqa: PT011
        moderator_remove_picture(report=report, moderator=moderator)

    assert Player.objects.get(pk=player.pk).picture_key == key


@pytest.mark.parametrize("action", ["remove_selected", "remove_and_block_selected"])
def test_the_admin_removes_nothing_from_a_closed_report(
    pictures_on: InMemoryStorage, action: str
) -> None:
    moderator = _moderator()
    player, report = _closed_report(moderator)
    key = Player.objects.get(pk=player.pk).picture_key
    client = Client()
    client.force_login(moderator)

    response = client.post(
        reverse("admin:players_picturereport_changelist"),
        {"action": action, "_selected_action": [str(report.pk)]},
        follow=True,
    )

    assert response.status_code == 200
    stored = Player.objects.get(pk=player.pk)
    assert stored.picture_key == key
    assert not stored.picture_upload_blocked
