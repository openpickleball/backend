"""Reporting a profile picture and closing reports (#169, ADR 0107).

Any active Account with a Player may report a picture it can see, with
one fixed reason, once while the report is open. A moderator closes a
report with a reason. Each create and close records one Audit Event.
Made-up data only.
"""

import pytest
from django.contrib.auth.models import Group
from django.core.files.storage import InMemoryStorage
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.models import (
    PictureReport,
    PictureReportReason,
    Player,
    Visibility,
)
from apps.players.picture_reports import (
    ReportExists,
    ReportRefused,
    close_report,
    delete_reporter_reports,
    report_picture,
)
from apps.players.pictures import NotAllowedToRemove, PicturesDisabled, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db

REASON = PictureReportReason.VIOLENCE_OR_HATE


def _with_picture() -> Player:
    player = PlayerFactory.create()
    return set_picture(player=player, actor=player.account, file=jpeg_upload())


def _reporter() -> User:
    account: User = PlayerFactory.create().account
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def test_a_player_reports_a_picture(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    reporter = _reporter()

    report = report_picture(player.pk, actor=reporter, reason=REASON)

    assert report.player_id == player.pk
    assert report.reporter_id == reporter.pk
    assert report.picture_version == player.picture_version
    assert report.is_open
    [event] = AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CREATE)
    assert event.actor_user_id == reporter.pk
    assert event.after == {"reason": REASON, "player": player.public_code}


def test_one_open_report_per_reporter(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    reporter = _reporter()
    report_picture(player.pk, actor=reporter, reason=REASON)

    with pytest.raises(ReportExists):
        report_picture(player.pk, actor=reporter, reason=REASON)

    assert PictureReport.objects.count() == 1


def test_an_unknown_reason_is_refused(pictures_on: InMemoryStorage) -> None:
    with pytest.raises(ValueError, match=r"^Choose one of the listed reasons\.$"):
        report_picture(_with_picture().pk, actor=_reporter(), reason="made_up")


def test_reports_are_refused_while_the_setting_is_off(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    player = _with_picture()
    settings.PROFILE_PICTURES_ENABLED = False

    with pytest.raises(PicturesDisabled):
        report_picture(player.pk, actor=_reporter(), reason=REASON)


def test_a_player_cannot_report_their_own(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()

    with pytest.raises(ReportRefused):
        report_picture(player.pk, actor=player.account, reason=REASON)


def test_a_hidden_picture_cannot_be_reported(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    player.privacy.picture_visibility = Visibility.PRIVATE
    player.privacy.save()

    with pytest.raises(ReportRefused) as hidden:
        report_picture(player.pk, actor=_reporter(), reason=REASON)
    with pytest.raises(ReportRefused) as missing:
        report_picture(PlayerFactory.create().pk, actor=_reporter(), reason=REASON)
    with pytest.raises(ReportRefused) as unknown:
        report_picture(0, actor=_reporter(), reason=REASON)

    assert str(hidden.value) == str(missing.value) == str(unknown.value)


def test_an_account_without_a_player_cannot_report(
    pictures_on: InMemoryStorage,
) -> None:
    with pytest.raises(ReportRefused):
        report_picture(_with_picture().pk, actor=UserFactory.create(), reason=REASON)


def test_a_moderator_closes_a_report(pictures_on: InMemoryStorage) -> None:
    report = report_picture(_with_picture().pk, actor=_reporter(), reason=REASON)
    moderator = _moderator()

    assert close_report(report, actor=moderator, reason="Made-up reason.") is True
    assert close_report(report, actor=moderator, reason="Made-up reason.") is False

    report.refresh_from_db()
    assert report.closed_at is not None
    [event] = AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CLOSE)
    assert event.actor_user_id == moderator.pk
    assert event.reason == "Made-up reason."
    assert event.after is not None
    assert event.after["rule"] == "moderator"


def test_closing_needs_a_moderator_and_a_reason(pictures_on: InMemoryStorage) -> None:
    report = report_picture(_with_picture().pk, actor=_reporter(), reason=REASON)

    with pytest.raises(NotAllowedToRemove):
        close_report(report, actor=_reporter(), reason="Made-up reason.")
    with pytest.raises(ValueError, match=r"^Give a reason to close the report\.$"):
        close_report(report, actor=_moderator(), reason="  ")

    report.refresh_from_db()
    assert report.is_open


def test_a_reporters_reports_are_deleted(pictures_on: InMemoryStorage) -> None:
    reporter = _reporter()
    report = report_picture(_with_picture().pk, actor=reporter, reason=REASON)

    assert delete_reporter_reports(reporter, actor=None) == 1

    assert not PictureReport.objects.filter(pk=report.pk).exists()
    [close] = AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CLOSE)
    assert close.after is not None
    assert close.after["rule"] == "reporter_deleted"
    assert AuditEvent.objects.filter(action=AuditAction.PICTURE_REPORT_CREATE).exists()
