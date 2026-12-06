"""A moderator blocks uploads through an open Picture Report on a player
who has no picture now (#169, ADR 0107): one ``player.picture_block``
event, the reports closed, and the admin says so. Made-up data only;
Pillow makes every image."""

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import remove_picture, set_picture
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


def _reported_without_picture() -> tuple[Player, PictureReport]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    remove_picture(player=player, actor=player.account)
    return player, report


def _act(client: Client, action: str, report: PictureReport) -> list[str]:
    response = client.post(
        reverse("admin:players_picturereport_changelist"),
        {"action": action, "_selected_action": [str(report.pk)]},
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_the_admin_blocks_and_closes(pictures_on: InMemoryStorage) -> None:
    player, report = _reported_without_picture()
    moderator = _moderator()
    client = Client()
    client.force_login(moderator)

    messages = _act(client, "remove_and_block_selected", report)

    assert any("uploads blocked" in message for message in messages)
    assert Player.objects.get(pk=player.pk).picture_upload_blocked
    [event] = AuditEvent.objects.filter(action=AuditAction.PLAYER_PICTURE_BLOCK)
    assert event.actor_user_id == moderator.pk
    assert event.after == {
        "fields": ["picture_upload_blocked"],
        "report_id": report.pk,
        "upload_blocked": True,
    }


def test_a_removal_alone_says_there_is_no_picture(
    pictures_on: InMemoryStorage,
) -> None:
    player, report = _reported_without_picture()
    client = Client()
    client.force_login(_moderator())

    messages = _act(client, "remove_selected", report)

    assert any("has no picture now" in message for message in messages)
    report.refresh_from_db()
    assert report.closed_at is None
    assert not Player.objects.get(pk=player.pk).picture_upload_blocked
