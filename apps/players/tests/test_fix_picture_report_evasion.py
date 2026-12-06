"""A player cannot dodge a Picture Report by replacing the picture (#169
review). A replace leaves open reports open, a moderator's removal through
any open report on the player removes the current picture whatever its
version, and the admin shows the current picture while a report is open.
Made-up data only; Pillow makes every image."""

import io

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse
from PIL import Image

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import report_picture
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


def _reported_then_replaced() -> tuple[Player, PictureReport]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload("red"))
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))
    return player, report


def test_a_replace_leaves_the_report_open(pictures_on: InMemoryStorage) -> None:
    _player, report = _reported_then_replaced()

    report.refresh_from_db()
    assert report.closed_at is None


def test_the_removal_takes_the_current_picture(pictures_on: InMemoryStorage) -> None:
    player, report = _reported_then_replaced()

    moderator_remove_picture(report=report, moderator=_moderator())

    stored = Player.objects.get(pk=player.pk)
    assert stored.picture_key == ""
    assert stored.picture_version == ""
    assert not PictureReport.objects.filter(
        player=player, closed_at__isnull=True
    ).exists()


def test_the_admin_shows_the_current_picture(pictures_on: InMemoryStorage) -> None:
    _player, report = _reported_then_replaced()
    client = Client()
    client.force_login(_moderator())

    response = client.get(
        reverse("admin:players_picturereport_picture", args=[report.pk])
    )

    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as shown:
        pixel = shown.convert("RGB").getpixel((256, 256))
    assert isinstance(pixel, tuple)
    red, _green, blue = pixel
    assert blue > red
