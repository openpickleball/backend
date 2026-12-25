"""The admin's removal action says the report no longer exists when the
report row was deleted while it ran, for example because the reporter's
Account was deleted (#169 review round 3). It does not say the player
has no picture. Made-up data only; Pillow makes every image."""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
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


def test_a_deleted_report_gets_its_own_message(
    pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    real = pictures.moderator_remove_picture

    def report_deleted_meanwhile(**kwargs: Any) -> bool:
        PictureReport.objects.filter(pk=kwargs["report"].pk).delete()
        return real(**kwargs)

    monkeypatch.setattr(pictures, "moderator_remove_picture", report_deleted_meanwhile)
    client = Client()
    client.force_login(moderator)

    response = client.post(
        reverse("admin:players_picturereport_changelist"),
        {"action": "remove_selected", "_selected_action": [str(report.pk)]},
        follow=True,
    )

    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any("the report no longer exists" in text for text in texts), texts
    assert not any("has no picture now" in text for text in texts), texts
    assert Player.objects.get(pk=player.pk).picture_key != ""
