"""The Picture Report admin (#169, ADR 0107).

A moderator sees open reports, the reported picture while the report
names the current one, and removes it (optionally blocking uploads) or
closes the report with a reason. The reporter shows only as their
Player's OPEN Code. Made-up data only; Pillow makes every image.
"""

from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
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
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
    stored_names,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

CHANGELIST = "admin:players_picturereport_changelist"


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _reported() -> tuple[Player, PictureReport, Player]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    return player, report, reporter


def _act(
    client: Client, action: str, reports: list[PictureReport], **extra: Any
) -> list[str]:
    data: dict[str, object] = {
        "action": action,
        "_selected_action": [str(report.pk) for report in reports],
        **extra,
    }
    response = client.post(reverse(CHANGELIST), data, follow=True)
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_a_moderator_sees_the_report_and_the_picture(
    pictures_on: InMemoryStorage,
) -> None:
    player, report, reporter = _reported()
    client = _client(_moderator())

    page = client.get(reverse("admin:players_picturereport_change", args=[report.pk]))

    assert page.status_code == 200
    html = page.content.decode()
    assert player.public_code in html
    assert reporter.public_code in html
    assert reporter.account.email not in html
    assert player.picture_key not in html
    picture_url = reverse("admin:players_picturereport_picture", args=[report.pk])
    assert picture_url in html
    picture = client.get(picture_url)
    assert picture.status_code == 200
    assert picture["Content-Type"] == "image/webp"
    assert "no-store" in picture["Cache-Control"]


def test_staff_without_the_permission_cannot_see_the_picture(
    pictures_on: InMemoryStorage,
) -> None:
    _player, report, _ = _reported()
    viewer: User = UserFactory.create(is_staff=True)
    viewer.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="players", codename="view_picturereport"
        )
    )

    response = _client(viewer).get(
        reverse("admin:players_picturereport_picture", args=[report.pk])
    )

    assert response.status_code == 403


def test_a_moderator_removes_a_picture(
    pictures_on: InMemoryStorage, mailoutbox: list[Any]
) -> None:
    player, report, _ = _reported()
    moderator = _moderator()

    messages = _act(_client(moderator), "remove_selected", [report])

    assert messages == ["1 picture(s) removed."]
    player.refresh_from_db()
    assert player.picture_key == ""
    assert player.picture_upload_blocked is False
    assert stored_names(pictures_on) == set()
    assert AuditEvent.objects.filter(
        action=AuditAction.PLAYER_PICTURE_REMOVE, actor_user=moderator
    ).exists()
    assert len(mailoutbox) == 1
    # The picture is gone, so the page no longer shows it.
    picture = _client(moderator).get(
        reverse("admin:players_picturereport_picture", args=[report.pk])
    )
    assert picture.status_code == 404


def test_a_moderator_removes_and_blocks(pictures_on: InMemoryStorage) -> None:
    player, report, _ = _reported()

    _act(_client(_moderator()), "remove_and_block_selected", [report])

    player.refresh_from_db()
    assert player.picture_upload_blocked is True


def test_a_moderator_closes_a_report_with_a_reason(
    pictures_on: InMemoryStorage,
) -> None:
    player, report, _ = _reported()
    client = _client(_moderator())

    assert _act(client, "close_selected", [report]) == [
        "Give a reason to close reports."
    ]
    assert _act(client, "close_selected", [report], reason="Made-up reason.") == [
        "1 report(s) closed."
    ]

    report.refresh_from_db()
    assert report.closed_at is not None
    player.refresh_from_db()
    assert player.picture_key != ""


def test_a_moderator_never_sees_reports_on_their_own_picture(
    pictures_on: InMemoryStorage,
) -> None:
    moderator = _moderator()
    own = PlayerFactory.create(account=moderator)
    set_picture(player=own, actor=moderator, file=jpeg_upload())
    report = report_picture(
        own.pk,
        actor=PlayerFactory.create().account,
        reason=PictureReportReason.OTHER,
    )

    response = _client(moderator).get(
        reverse("admin:players_picturereport_change", args=[report.pk])
    )

    assert response.status_code == 302


def test_a_lookup_on_the_reporter_is_refused(pictures_on: InMemoryStorage) -> None:
    _player, _report, reporter = _reported()

    response = _client(_moderator()).get(
        reverse(CHANGELIST), {"reporter__id__exact": str(reporter.account_id)}
    )

    assert response.status_code == 400


def test_the_player_admin_shows_only_whether_there_is_a_picture(
    pictures_on: InMemoryStorage,
) -> None:
    player, _report, _ = _reported()

    page = _client(_moderator()).get(
        reverse("admin:players_player_change", args=[player.pk])
    )

    html = page.content.decode()
    assert "Has a profile picture" in html
    assert player.picture_key not in html
    assert player.picture_version not in html
