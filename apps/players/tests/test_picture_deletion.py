"""Account deletion and the under-13 removal remove the profile picture
and the Account's Picture Reports (#169, ADR 0107, ADR 0048).

Made-up data only; Pillow makes every image.
"""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage
from pytest_django.fixtures import Settings

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
    stored_names,
)
from apps.players.underage import remove_underage_player

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def _with_picture() -> Player:
    player = PlayerFactory.create()
    return set_picture(player=player, actor=player.account, file=jpeg_upload())


def _report(player: Player, reporter: User) -> PictureReport:
    return report_picture(player.pk, actor=reporter, reason=PictureReportReason.OTHER)


def _keep(player: Player) -> None:
    """Make the Player kept by deletion: a staff action names it."""
    from apps.matches.tests.factories import MatchParticipantFactory

    MatchParticipantFactory.create(player=player)


def _closes(rule: str) -> list[AuditEvent]:
    return [
        event
        for event in AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CLOSE)
        if event.after is not None and event.after.get("rule") == rule
    ]


def test_deletion_removes_the_picture_and_closes_reports_on_it(
    pictures_on: InMemoryStorage,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
) -> None:
    player = _with_picture()
    report = _report(player, PlayerFactory.create().account)
    _keep(player)
    # Deletion works with the setting off too.
    settings.PROFILE_PICTURES_ENABLED = False

    with django_capture_on_commit_callbacks(execute=True):
        result = delete_account(player.account, actor=player.account)

    assert result.player_kept is True
    player.refresh_from_db()
    assert (player.picture_key, player.picture_version) == ("", "")
    assert stored_names(pictures_on) == set()
    report.refresh_from_db()
    assert report.closed_at is not None
    assert len(_closes("player_deleted")) == 1


def test_deletion_of_an_unkept_player_deletes_the_objects(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    player = _with_picture()

    with django_capture_on_commit_callbacks(execute=True):
        result = delete_account(player.account, actor=player.account)

    assert result.player_kept is False
    assert not Player.objects.filter(pk=player.pk).exists()
    assert stored_names(pictures_on) == set()


def test_deletion_deletes_the_reports_the_account_filed(
    pictures_on: InMemoryStorage,
) -> None:
    reporter = PlayerFactory.create().account
    report = _report(_with_picture(), reporter)

    delete_account(reporter, actor=reporter)

    assert not PictureReport.objects.filter(pk=report.pk).exists()
    assert len(_closes("reporter_deleted")) == 1


def test_the_under_13_removal_removes_the_picture(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    player = _with_picture()
    _keep(player)
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))

    with django_capture_on_commit_callbacks(execute=True):
        remove_underage_player(player, moderator=moderator)

    player.refresh_from_db()
    assert player.picture_key == ""
    assert stored_names(pictures_on) == set()
    [event] = AuditEvent.objects.filter(action=AuditAction.PLAYER_UNDERAGE_REMOVE)
    assert event.after is not None
    assert "picture" in event.after["fields"]
