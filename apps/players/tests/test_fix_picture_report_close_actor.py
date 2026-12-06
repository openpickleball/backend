"""A report on a player's picture never reaches that player's data export
(#169 review). Closing it for a removal that is not a moderator's (the
player's own removal, Account deletion, the under-13 removal) records no
actor, so the event is never "made by" the reported Account or anyone who
is not the moderator closing it. Made-up data only; Pillow makes every
image."""

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.exports.builder import build_export
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import remove_picture, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)
from apps.players.underage import remove_underage_player

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def _reported() -> Player:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    reporter = PlayerFactory.create()
    report_picture(player.pk, actor=reporter.account, reason=PictureReportReason.OTHER)
    return player


def _closes() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CLOSE))


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def test_the_own_removal_keeps_the_report_open_and_out_of_the_export(
    pictures_on: InMemoryStorage,
) -> None:
    player = _reported()

    assert remove_picture(player=player, actor=player.account)

    assert _closes() == []
    [report] = PictureReport.objects.filter(player=player)
    assert report.closed_at is None
    export = build_export(player.account).model_dump_json()
    assert AuditAction.PICTURE_REPORT_CLOSE.value not in export
    assert AuditAction.PICTURE_REPORT_CREATE.value not in export


def test_deletion_by_staff_closes_with_no_actor(
    pictures_on: InMemoryStorage,
) -> None:
    player = _reported()
    MatchParticipantFactory.create(player=player)
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)

    delete_account(player.account, actor=staff)

    [close] = _closes()
    assert close.actor_user_id is None


def test_the_under_13_removal_closes_with_no_actor(
    pictures_on: InMemoryStorage,
) -> None:
    player = _reported()
    MatchParticipantFactory.create(player=player)

    remove_underage_player(player, moderator=_moderator())

    [close] = _closes()
    assert close.actor_user_id is None
