"""The data export's profile picture and Picture Reports (#169, ADR 0107,
ADR 0051). Made-up data only; Pillow makes every image."""

import base64
import io
import json

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import InMemoryStorage
from PIL import Image
from pytest_django.fixtures import Settings

from apps.audit.models import AuditEvent
from apps.exports.builder import build_export
from apps.players.models import PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import jpeg_upload, picture_storage, pictures_on

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def test_the_export_holds_the_512_picture(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    # The player's own data, whatever the setting.
    settings.PROFILE_PICTURES_ENABLED = False

    export = build_export(player.account)

    assert export.profile_picture is not None
    assert export.profile_picture.content_type == "image/webp"
    assert export.profile_picture.size == 512
    with Image.open(io.BytesIO(base64.b64decode(export.profile_picture.data))) as image:
        assert image.format == "WEBP"
        assert image.size == (512, 512)
    text = export.model_dump_json()
    assert player.picture_key not in text


def test_no_picture_is_null(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()

    assert build_export(player.account).profile_picture is None


def test_the_export_lists_the_reports_the_account_filed(
    pictures_on: InMemoryStorage,
) -> None:
    reported = PlayerFactory.create()
    set_picture(player=reported, actor=reported.account, file=jpeg_upload())
    reporter = PlayerFactory.create().account
    report_picture(reported.pk, actor=reporter, reason=PictureReportReason.OTHER)

    mine = build_export(reporter)
    theirs = build_export(reported.account)

    [row] = mine.picture_reports
    assert row.player == reported.public_code
    assert row.reason == PictureReportReason.OTHER
    assert row.closed_at is None
    # The reported player never learns who reported them.
    assert theirs.picture_reports == []
    assert reporter.email not in theirs.model_dump_json()


def test_the_moderator_removal_event_shows_no_report_id(
    pictures_on: InMemoryStorage,
) -> None:
    from django.contrib.auth.models import Group

    from apps.accounts.tests.factories import UserFactory
    from apps.matches.permissions import MODERATOR_GROUP
    from apps.players.pictures import moderator_remove_picture

    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    report = report_picture(
        player.pk,
        actor=PlayerFactory.create().account,
        reason=PictureReportReason.OTHER,
    )
    moderator = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    moderator_remove_picture(report=report, moderator=moderator)
    assert AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(Player),
        target_object_id=str(player.pk),
    ).exists()

    events = json.loads(build_export(player.account).model_dump_json())["audit_events"]

    removal = [event for event in events if event["action"] == "player.picture_remove"]
    assert removal
    assert "report_id" not in json.dumps(removal)
