"""A moderator's block of a player with no picture closes the open reports
with its own rule, not ``moderator_removed`` (#169 review round 3), so
the close events agree with the ``player.picture_block`` event. Made-up
data only; Pillow makes every image."""

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import PictureReportReason
from apps.players.picture_reports import report_picture
from apps.players.pictures import moderator_remove_picture, remove_picture, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def test_a_block_closes_with_the_block_rule(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    remove_picture(player=player, actor=player.account)
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))

    assert not moderator_remove_picture(
        report=report, moderator=moderator, block_uploads=True
    )

    [close] = AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CLOSE)
    assert close.after is not None
    assert close.after["rule"] == "moderator_blocked"
