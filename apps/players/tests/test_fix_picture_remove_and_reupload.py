"""A player cannot dodge a Picture Report by removing the picture and
uploading another (#169 review round 2). The player's own removal leaves
open reports open, a moderator removes the new picture through the old
report, and on a player with no picture a moderator can still block
uploads and close the reports, with no email about a removed picture.
Made-up data only; Pillow makes every image."""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import (
    UploadNotAllowed,
    moderator_remove_picture,
    remove_picture,
    set_picture,
)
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


def _reported_then_removed() -> tuple[Player, PictureReport]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload("red"))
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    assert remove_picture(player=player, actor=player.account)
    return player, report


def test_the_own_removal_leaves_the_report_open(
    pictures_on: InMemoryStorage,
) -> None:
    _player, report = _reported_then_removed()

    report.refresh_from_db()
    assert report.closed_at is None


def test_the_new_picture_is_removed_through_the_old_report(
    pictures_on: InMemoryStorage,
) -> None:
    player, report = _reported_then_removed()
    set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))

    moderator_remove_picture(report=report, moderator=_moderator(), block_uploads=True)

    stored = Player.objects.get(pk=player.pk)
    assert stored.picture_key == ""
    assert stored.picture_upload_blocked
    report.refresh_from_db()
    assert report.closed_at is not None


def test_a_block_without_a_picture_closes_and_sends_no_removal_email(
    pictures_on: InMemoryStorage,
    mailoutbox: list[Any],
    django_capture_on_commit_callbacks: Any,
) -> None:
    player, report = _reported_then_removed()

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_picture(
            report=report, moderator=_moderator(), block_uploads=True
        )

    stored = Player.objects.get(pk=player.pk)
    assert stored.picture_upload_blocked
    report.refresh_from_db()
    assert report.closed_at is not None
    assert mailoutbox == []
    with pytest.raises(UploadNotAllowed):
        set_picture(player=stored, actor=stored.account, file=jpeg_upload("green"))
