"""Reports of a Club's picture, and a moderator's removal (#885, ADR 0172).

Any active Account with a Player that can see the picture reports it once
while that report is open. A moderator who is no admin of the Club removes
the current picture through an open report, and may block further uploads.
The Club's admins are told of a removal, and never of a report. Made-up
data only.
"""

import json
from typing import Any

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import InMemoryStorage
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.deletion import delete_account
from apps.accounts.locks import hold_active_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import club_pictures
from apps.clubs.club_moderation import take_down_club
from apps.clubs.club_picture_reports import (
    ClubPictureReportExists,
    ClubPictureReportRefused,
    close_club_picture_report,
    delete_reporter_club_picture_reports,
    report_club_picture,
)
from apps.clubs.club_pictures import (
    ClubPicturesDisabled,
    moderator_remove_club_picture,
    remove_club_picture,
    set_club_picture,
)
from apps.clubs.club_reports import NotAllowedToModerate
from apps.clubs.models import (
    Club,
    ClubPictureReport,
    ClubPictureReportReason,
    ClubRole,
)
from apps.clubs.self_service import Conflict
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubPictureReportFactory,
    ClubRoleFactory,
)
from apps.clubs.tests.moderators import moderator
from apps.clubs.tests.picture_support import (
    after,
    assert_no_picture_value,
    club_admin,
    club_pictures_on,
    club_with_picture,
    events,
    picture_objects,
    picture_report,
    upload,
)
from apps.exports.builder import build_export
from apps.players.pictures import PictureChanged, ReportClosed
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    stored_names,
)

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db

REASON = "Made-up moderator reason."
OTHER = ClubPictureReportReason.OTHER


def _take_down(club: Club) -> None:
    Club.objects.filter(pk=club.pk).update(taken_down_at=timezone.now())


# Reporting


def test_a_player_reports_a_picture(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    reporter = PlayerFactory.create().account

    report = report_club_picture(
        club.pk, actor=reporter, reason=ClubPictureReportReason.SHOWS_A_PERSON
    )

    assert report.is_open
    assert report.reporter_id == reporter.pk
    assert report.picture_version == club.picture_version
    [event] = events(AuditAction.CLUB_PICTURE_REPORT_CREATE)
    assert event.after == {"reason": "shows_a_person", "club": club.public_code}
    assert event.actor_user_id == reporter.pk
    assert event.target_object_id == str(report.pk)
    assert_no_picture_value(club.picture_key, club.picture_version)


def test_one_open_report_per_account(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    first = picture_report(club)
    # A replace does not allow a second one.
    upload(club)

    with pytest.raises(ClubPictureReportExists):
        report_club_picture(club.pk, actor=first.reporter, reason=OTHER)

    close_club_picture_report(first, actor=moderator(), reason=REASON)
    report_club_picture(club.pk, actor=first.reporter, reason=OTHER)
    assert ClubPictureReport.objects.count() == 2


def test_an_unknown_reason_is_refused(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()

    with pytest.raises(ValueError, match="listed reasons") as caught:
        report_club_picture(
            club.pk, actor=PlayerFactory.create().account, reason="made-up-MARKER"
        )

    assert "MARKER" not in str(caught.value)


def test_a_picture_nobody_can_see_cannot_be_reported(
    club_pictures_on: InMemoryStorage,
) -> None:
    player = PlayerFactory.create().account
    taken_down = club_with_picture()
    _take_down(taken_down)

    for club_id in (ClubFactory.create().pk, taken_down.pk, taken_down.pk + 1000):
        with pytest.raises(ClubPictureReportRefused):
            report_club_picture(club_id, actor=player, reason=OTHER)

    assert not ClubPictureReport.objects.exists()


def test_an_account_without_a_player_or_inactive_cannot_report(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    inactive = PlayerFactory.create().account
    User.objects.filter(pk=inactive.pk).update(is_active=False)

    for account in (UserFactory.create(), inactive):
        with pytest.raises(ClubPictureReportRefused):
            report_club_picture(club.pk, actor=account, reason=OTHER)


def test_an_admin_of_a_taken_down_club_can_still_report_its_picture(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    admin = club_admin(club)
    _take_down(club)

    assert report_club_picture(club.pk, actor=admin, reason=OTHER).is_open


def test_reports_are_refused_while_the_switch_is_off(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    club = club_with_picture()
    settings.CLUB_PICTURES_ENABLED = False

    with pytest.raises(ClubPicturesDisabled):
        picture_report(club)


# Closing


def test_a_moderator_closes_a_report_with_a_reason(
    club_pictures_on: InMemoryStorage,
) -> None:
    report = picture_report(club_with_picture())
    actor = moderator()

    with pytest.raises(ValueError, match="Give a reason"):
        close_club_picture_report(report, actor=actor, reason="  ")
    assert close_club_picture_report(report, actor=actor, reason=REASON) is True
    assert close_club_picture_report(report, actor=actor, reason=REASON) is False

    report.refresh_from_db()
    assert not report.is_open
    [event] = events(AuditAction.CLUB_PICTURE_REPORT_CLOSE)
    assert after(event)["rule"] == "moderator"
    assert event.reason == REASON
    assert event.actor_user_id == actor.pk


def _staff_without_the_permission(club: Club) -> User:
    account: User = UserFactory.create(is_staff=True)
    return account


def _moderator_who_is_an_admin(club: Club) -> User:
    account = moderator()
    ClubRoleFactory.create(club=club, account=account)
    return account


def _superuser_who_is_an_admin(club: Club) -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _inactive_moderator(club: Club) -> User:
    account = moderator()
    User.objects.filter(pk=account.pk).update(is_active=False)
    return account


@pytest.mark.parametrize(
    "make",
    [
        _staff_without_the_permission,
        _moderator_who_is_an_admin,
        _superuser_who_is_an_admin,
        _inactive_moderator,
    ],
)
def test_nobody_else_acts_on_a_report(
    club_pictures_on: InMemoryStorage, make: Any
) -> None:
    club = club_with_picture()
    report = picture_report(club)
    actor = make(club)

    with pytest.raises(NotAllowedToModerate):
        moderator_remove_club_picture(report=report, moderator=actor)
    if make is not _inactive_moderator:
        with pytest.raises(NotAllowedToModerate):
            close_club_picture_report(report, actor=actor, reason=REASON)

    report.refresh_from_db()
    assert report.is_open
    assert stored_names(club_pictures_on) == picture_objects(club)


# A moderator's removal


@pytest.mark.parametrize("taken_down", [False, True])
@pytest.mark.parametrize("enabled", [True, False])
def test_a_moderator_removes_the_current_picture(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
    taken_down: bool,
    enabled: bool,
) -> None:
    club = club_with_picture()
    report, other = picture_report(club), picture_report(club)
    elsewhere = picture_report(club_with_picture())
    # A replace never dodges the report.
    upload(club, "blue")
    key, version = club.picture_key, club.picture_version
    if taken_down:
        _take_down(club)
    settings.CLUB_PICTURES_ENABLED = enabled
    actor = moderator()

    with django_capture_on_commit_callbacks(execute=True):
        assert moderator_remove_club_picture(report=report, moderator=actor) is True

    club.refresh_from_db()
    assert (club.picture_key, club.picture_version) == ("", "")
    assert club.picture_upload_blocked is False
    assert stored_names(club_pictures_on) == picture_objects(elsewhere.club)
    [event] = events(AuditAction.CLUB_PICTURE_REMOVE)
    assert event.after == {
        "fields": ["picture"],
        "by": "moderator",
        "report_id": report.pk,
        "upload_blocked": False,
    }
    assert event.actor_user_id == actor.pk
    assert event.target_object_id == str(club.pk)
    closes = events(AuditAction.CLUB_PICTURE_REPORT_CLOSE)
    assert [close.target_object_id for close in closes] == [
        str(report.pk),
        str(other.pk),
    ]
    assert {after(close)["rule"] for close in closes} == {"moderator_removed"}
    elsewhere.refresh_from_db()
    assert elsewhere.is_open
    assert_no_picture_value(key, version)


def test_a_moderator_blocks_further_uploads(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    report = picture_report(club)

    assert moderator_remove_club_picture(
        report=report, moderator=moderator(), block_uploads=True
    )

    club.refresh_from_db()
    assert club.picture_upload_blocked is True
    [event] = events(AuditAction.CLUB_PICTURE_REMOVE)
    assert after(event)["upload_blocked"] is True
    with pytest.raises(Conflict):
        set_club_picture(club.pk, actor=club_admin(club), file=jpeg_upload())


def test_uploads_can_be_blocked_with_no_picture_now(
    club_pictures_on: InMemoryStorage,
    mailoutbox: list[EmailMultiAlternatives],
    django_capture_on_commit_callbacks: Any,
) -> None:
    club = club_with_picture()
    report = picture_report(club)
    remove_club_picture(club.pk, actor=club_admin(club))
    actor = moderator()

    with pytest.raises(PictureChanged):
        moderator_remove_club_picture(report=report, moderator=actor)
    with django_capture_on_commit_callbacks(execute=True):
        assert (
            moderator_remove_club_picture(
                report=report, moderator=actor, block_uploads=True
            )
            is False
        )

    club.refresh_from_db()
    assert club.picture_upload_blocked is True
    [event] = events(AuditAction.CLUB_PICTURE_BLOCK)
    assert event.after == {
        "fields": ["picture_upload_blocked"],
        "report_id": report.pk,
        "upload_blocked": True,
    }
    [close] = events(AuditAction.CLUB_PICTURE_REPORT_CLOSE)
    assert after(close)["rule"] == "moderator_blocked"
    assert mailoutbox == []


def test_a_closed_or_missing_report_removes_nothing(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    closed, gone = picture_report(club), picture_report(club)
    still_open = picture_report(club)
    actor = moderator()
    close_club_picture_report(closed, actor=actor, reason=REASON)
    ClubPictureReport.objects.filter(pk=gone.pk).delete()

    with pytest.raises(ReportClosed):
        moderator_remove_club_picture(report=closed, moderator=actor)
    with pytest.raises(ClubPictureReport.DoesNotExist):
        moderator_remove_club_picture(report=gone, moderator=actor)

    still_open.refresh_from_db()
    assert still_open.is_open
    assert stored_names(club_pictures_on) == picture_objects(club)


def test_a_moderator_who_became_an_admin_meanwhile_removes_nothing(
    club_pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = club_with_picture()
    report = picture_report(club)
    actor = moderator()

    def slow(account_id: int) -> bool:
        ClubRoleFactory.create(club=club, account=actor)
        return hold_active_account(account_id)

    monkeypatch.setattr(club_pictures, "hold_active_account", slow)

    with pytest.raises(NotAllowedToModerate):
        moderator_remove_club_picture(report=report, moderator=actor)

    assert Club.objects.get(pk=club.pk).picture_key == club.picture_key


def test_a_take_down_leaves_picture_reports_open(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = picture_report(club)

    take_down_club(club.pk, actor=moderator(), reason=REASON)

    report.refresh_from_db()
    assert report.is_open
    assert stored_names(club_pictures_on) == picture_objects(club)


# What the Club's admins are told


@pytest.mark.parametrize("block", [False, True])
def test_the_admins_are_told_once_and_not_of_a_report(
    club_pictures_on: InMemoryStorage,
    mailoutbox: list[EmailMultiAlternatives],
    django_capture_on_commit_callbacks: Any,
    block: bool,
) -> None:
    club = club_with_picture(name="Made-up Riverside Club")
    second = club_admin(club)
    report = picture_report(club, ClubPictureReportReason.VIOLENCE_OR_HATE)
    picture_report(club)
    actor = moderator()
    assert mailoutbox == []

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_club_picture(
            report=report, moderator=actor, block_uploads=block
        )

    admins = User.objects.filter(club_roles__club=club)
    assert sorted(mail.to[0] for mail in mailoutbox) == sorted(
        admin.email for admin in admins
    )
    assert second.email in {mail.to[0] for mail in mailoutbox}
    for mail in mailoutbox:
        text = "\n".join([str(mail.subject), str(mail.body), str(mail.alternatives)])
        assert club.public_code in text
        assert "removed the picture of club" in text
        assert ("can no longer upload" in text) is block
        assert "security@openpb.org" in text
        for word in ("report", "hate", club.name, actor.email, report.reporter.email):
            assert word.lower() not in text.lower()
        assert club.picture_version not in text


def test_a_report_a_close_and_an_admins_own_changes_send_nothing(
    club_pictures_on: InMemoryStorage,
    mailoutbox: list[EmailMultiAlternatives],
    django_capture_on_commit_callbacks: Any,
) -> None:
    club = club_with_picture()
    with django_capture_on_commit_callbacks(execute=True):
        report = picture_report(club)
        close_club_picture_report(report, actor=moderator(), reason=REASON)
        upload(club)
        actor = ClubRole.objects.filter(club=club).earliest("pk").account
        remove_club_picture(club.pk, actor=actor)

    assert mailoutbox == []


# Account deletion


def test_a_reporters_reports_are_deleted(club_pictures_on: InMemoryStorage) -> None:
    report = picture_report(club_with_picture())
    closed = ClubPictureReportFactory.create(
        reporter=report.reporter, closed_at=timezone.now()
    )
    other = picture_report(report.club)

    assert delete_reporter_club_picture_reports(report.reporter, actor=None) == 2

    assert list(ClubPictureReport.objects.all()) == [other]
    [event] = events(AuditAction.CLUB_PICTURE_REPORT_CLOSE)
    assert after(event)["rule"] == "reporter_deleted"
    assert event.actor_user_id is None
    assert not AuditEvent.objects.filter(
        target_object_id=str(closed.pk), action=AuditAction.CLUB_PICTURE_REPORT_CLOSE
    ).exists()


def test_deleting_the_account_deletes_its_reports_and_their_log_entries(
    club_pictures_on: InMemoryStorage,
) -> None:
    report = picture_report(club_with_picture())
    other = picture_report(report.club)
    LogEntry.objects.create(
        user=moderator(),
        content_type=ContentType.objects.get_for_model(ClubPictureReport),
        object_id=str(report.pk),
        action_flag=CHANGE,
    )

    delete_account(report.reporter, actor=report.reporter)

    assert list(ClubPictureReport.objects.all()) == [other]
    [event] = events(AuditAction.CLUB_PICTURE_REPORT_CLOSE)
    assert after(event)["rule"] == "reporter_deleted"
    assert event.actor_user_id is None
    assert not LogEntry.objects.exists()


def test_the_picture_stays_when_its_uploader_and_last_admin_is_deleted(
    club_pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    club = ClubFactory.create()
    account = club_admin(club)
    set_club_picture(club.pk, actor=account, file=jpeg_upload())
    club.refresh_from_db()

    with django_capture_on_commit_callbacks(execute=True):
        delete_account(account, actor=account)

    assert not ClubRole.objects.filter(club=club).exists()
    club.refresh_from_db()
    assert picture_objects(club) == stored_names(club_pictures_on)
    assert club_pictures.picture_shown(club)


# The data export


def test_the_export_lists_the_reporters_own_reports(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = picture_report(club, ClubPictureReportReason.SHOWS_A_PERSON)
    picture_report(club)
    closer = moderator()
    close_club_picture_report(report, actor=closer, reason=REASON)

    exported = build_export(report.reporter).model_dump(mode="json")

    [entry] = exported["club_picture_reports"]
    assert set(entry) == {"club", "reason", "created_at", "closed_at"}
    assert (entry["club"], entry["reason"]) == (club.public_code, "shows_a_person")
    assert entry["closed_at"] is not None
    text = json.dumps(exported)
    for hidden in (REASON, closer.email, club.picture_key, club.picture_version):
        assert hidden not in text


def test_an_admins_export_says_nothing_of_a_report(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = ClubFactory.create()
    admin = club_admin(club)
    set_club_picture(club.pk, actor=admin, file=jpeg_upload())
    report = picture_report(club)

    exported = build_export(admin).model_dump(mode="json")

    assert exported["club_picture_reports"] == []
    text = json.dumps(exported)
    assert "club_picture_report." not in text
    assert report.reporter.email not in text
