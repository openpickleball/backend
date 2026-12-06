"""The admin's removal action goes on when a reported Player is deleted
while it runs (#169 review round 3): that report counts as gone, and the
other selected reports are still acted on. Made-up data only; Pillow
makes every image."""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.players import pictures
from apps.players.models import PictureReport, PictureReportReason, Player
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


def _reported() -> tuple[Player, PictureReport]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    return player, report


def test_a_deleted_player_is_skipped_and_the_rest_go_on(
    pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone, first = _reported()
    kept, second = _reported()
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    real = pictures.moderator_remove_picture

    def player_deleted_meanwhile(**kwargs: Any) -> bool:
        if kwargs["report"].pk == first.pk:
            Player.objects.filter(pk=gone.pk).delete()
        return real(**kwargs)

    monkeypatch.setattr(pictures, "moderator_remove_picture", player_deleted_meanwhile)
    client = Client()
    client.force_login(moderator)

    response = client.post(
        reverse("admin:players_picturereport_changelist"),
        {
            "action": "remove_selected",
            "_selected_action": [str(first.pk), str(second.pk)],
        },
        follow=True,
    )

    assert response.status_code == 200
    assert Player.objects.get(pk=kept.pk).picture_key == ""
