"""Setting, removing, and moderating profile pictures (#169, ADR 0107).

Only the player sets their own picture, from 18, while the setting is on
and no moderator blocked uploads. The player and a moderator remove it
whatever the setting. Every change records one Audit Event that names the
field ``picture`` and never the key, version, or URL, and the replaced or
removed objects are deleted after commit. Made-up data only.
"""

import json
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.permissions import MODERATOR_GROUP
from apps.players import pictures, tasks
from apps.players.models import (
    PictureDeletion,
    PictureReport,
    PictureReportReason,
    Player,
    Visibility,
)
from apps.players.picture_reports import report_picture
from apps.players.pictures import (
    UPLOAD_BLOCKED_MESSAGE,
    UPLOAD_NOT_ALLOWED_MESSAGE,
    NotAllowedToRemove,
    PictureChanged,
    PictureRefused,
    PicturesDisabled,
    UploadNotAllowed,
    may_upload,
    moderator_remove_picture,
    picture_shown_to,
    picture_url,
    remove_picture,
    set_picture,
)
from apps.players.services import NotOwnPlayer
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
    stored_names,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def _with_picture(player: Player | None = None) -> Player:
    player = player or PlayerFactory.create()
    return set_picture(player=player, actor=player.account, file=jpeg_upload())


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _report(player: Player) -> PictureReport:
    reporter = PlayerFactory.create().account
    return report_picture(
        player.pk, actor=reporter, reason=PictureReportReason.SEXUAL_CONTENT
    )


def _events(action: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _keys_absent(event: AuditEvent, player: Player) -> None:
    text = json.dumps([event.before, event.after, event.reason])
    assert player.picture_key == "" or player.picture_key not in text
    assert player.picture_version == "" or player.picture_version not in text


# Setting a picture.


def test_the_player_sets_a_picture(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    player = PlayerFactory.create()

    with django_capture_on_commit_callbacks(execute=True):
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    player.refresh_from_db()
    assert len(player.picture_key) == 32
    assert len(player.picture_version) == 32
    assert player.picture_key != player.picture_version
    assert stored_names(pictures_on) == {
        f"pictures/{player.picture_key}/128.webp",
        f"pictures/{player.picture_key}/512.webp",
    }
    [event] = _events(AuditAction.PLAYER_PICTURE_SET)
    assert event.after == {"fields": ["picture"], "replaced": False}
    assert event.actor_user_id == player.account_id
    _keys_absent(event, player)


def test_the_url_names_the_code_version_and_size(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()

    assert picture_url(player, 128) == (
        f"/api/v1/players/{player.public_code}/picture/{player.picture_version}/128"
    )


def test_replacing_deletes_the_old_objects_after_commit(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    player = _with_picture()
    old_key = player.picture_key

    with django_capture_on_commit_callbacks(execute=True):
        set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))

    player.refresh_from_db()
    assert player.picture_key != old_key
    assert {name.split("/")[1] for name in stored_names(pictures_on)} == {
        player.picture_key
    }
    assert not PictureDeletion.objects.exists()
    assert _events(AuditAction.PLAYER_PICTURE_SET)[-1].after == {
        "fields": ["picture"],
        "replaced": True,
    }


def test_replacing_closes_open_reports(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    report = _report(player)

    set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))

    report.refresh_from_db()
    assert report.closed_at is not None
    [close] = _events(AuditAction.PICTURE_REPORT_CLOSE)
    assert close.after is not None
    assert close.after["rule"] == "picture_replaced"


def test_nothing_is_stored_while_the_setting_is_off(
    picture_storage: InMemoryStorage,
) -> None:
    player = PlayerFactory.create()

    with pytest.raises(PicturesDisabled):
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    assert stored_names(picture_storage) == set()
    player.refresh_from_db()
    assert player.picture_key == ""


def test_a_player_aged_13_to_17_cannot_upload(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create(minor=True)

    with pytest.raises(UploadNotAllowed) as caught:
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    assert str(caught.value) == UPLOAD_NOT_ALLOWED_MESSAGE
    assert stored_names(pictures_on) == set()
    assert not may_upload(player)


def test_a_player_with_no_birth_data_cannot_upload(
    pictures_on: InMemoryStorage,
) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)
    player.refresh_from_db()

    with pytest.raises(UploadNotAllowed):
        set_picture(player=player, actor=player.account, file=jpeg_upload())


def test_a_blocked_player_cannot_upload(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(picture_upload_blocked=True)
    player.refresh_from_db()

    with pytest.raises(UploadNotAllowed) as caught:
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    assert str(caught.value) == UPLOAD_BLOCKED_MESSAGE


@pytest.mark.parametrize("who", ["other", "anonymous", "none"])
def test_only_the_player_sets_a_picture(pictures_on: InMemoryStorage, who: str) -> None:
    player = PlayerFactory.create()
    actors: dict[str, User | AnonymousUser | None] = {
        "other": PlayerFactory.create().account,
        "anonymous": AnonymousUser(),
        "none": None,
    }
    actor = actors[who]

    with pytest.raises(NotOwnPlayer):
        set_picture(player=player, actor=actor, file=jpeg_upload())

    assert stored_names(pictures_on) == set()


def test_an_inactive_account_cannot_upload(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    account = player.account
    User.objects.filter(pk=account.pk).update(is_active=False)

    with pytest.raises(NotOwnPlayer):
        set_picture(player=player, actor=account, file=jpeg_upload())

    assert stored_names(pictures_on) == set()


def test_a_refused_file_stores_nothing(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    text = SimpleUploadedFile("x.jpg", b"not an image", "image/jpeg")

    with pytest.raises(PictureRefused):
        set_picture(player=player, actor=player.account, file=text)

    assert stored_names(pictures_on) == set()
    assert not _events(AuditAction.PLAYER_PICTURE_SET)


def test_a_failed_transaction_deletes_the_new_objects(
    pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = PlayerFactory.create()

    def fail(**kwargs: object) -> None:
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(pictures, "record_event", fail)

    with pytest.raises(RuntimeError):
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    assert stored_names(pictures_on) == set()
    player.refresh_from_db()
    assert player.picture_key == ""


# Removing a picture.


def test_the_player_removes_the_picture(
    pictures_on: InMemoryStorage,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
) -> None:
    player = _with_picture()
    report = _report(player)
    # Removal works with the setting off, so no stored face is stranded.
    settings.PROFILE_PICTURES_ENABLED = False

    with django_capture_on_commit_callbacks(execute=True):
        assert remove_picture(player=player, actor=player.account) is True

    player.refresh_from_db()
    assert (player.picture_key, player.picture_version) == ("", "")
    assert stored_names(pictures_on) == set()
    [event] = _events(AuditAction.PLAYER_PICTURE_REMOVE)
    assert event.after == {"fields": ["picture"], "by": "player"}
    report.refresh_from_db()
    assert report.closed_at is not None


def test_removing_no_picture_changes_nothing(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()

    assert remove_picture(player=player, actor=player.account) is False
    assert not _events(AuditAction.PLAYER_PICTURE_REMOVE)


def test_only_the_player_removes_it(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()

    with pytest.raises(NotOwnPlayer):
        remove_picture(player=player, actor=PlayerFactory.create().account)


# Who sees it.


def test_signed_in_players_see_an_adults_picture(
    pictures_on: InMemoryStorage,
) -> None:
    player = _with_picture()
    loaded = Player.objects.select_related("privacy", "account").get(pk=player.pk)

    assert picture_shown_to(loaded, PlayerFactory.create().account)
    assert picture_shown_to(loaded, player.account)
    assert not picture_shown_to(loaded, AnonymousUser())
    assert not picture_shown_to(loaded, None)


def test_a_private_picture_is_shown_only_to_the_player(
    pictures_on: InMemoryStorage,
) -> None:
    player = _with_picture()
    player.privacy.picture_visibility = Visibility.PRIVATE
    player.privacy.save()
    loaded = Player.objects.select_related("privacy", "account").get(pk=player.pk)

    assert not picture_shown_to(loaded, PlayerFactory.create().account)
    assert picture_shown_to(loaded, player.account)


def test_an_inactive_players_picture_is_hidden(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    User.objects.filter(pk=player.account_id).update(is_active=False)
    loaded = Player.objects.select_related("privacy", "account").get(pk=player.pk)

    assert not picture_shown_to(loaded, PlayerFactory.create().account)


def test_nothing_is_shown_while_the_setting_is_off(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    player = _with_picture()
    settings.PROFILE_PICTURES_ENABLED = False
    loaded = Player.objects.select_related("privacy", "account").get(pk=player.pk)

    assert not picture_shown_to(loaded, player.account)


# A moderator's removal.


def test_a_moderator_removes_a_reported_picture(
    pictures_on: InMemoryStorage,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    player = _with_picture()
    report = _report(player)
    second = _report(player)
    moderator = _moderator()

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_picture(report=report, moderator=moderator)

    player.refresh_from_db()
    assert player.picture_key == ""
    assert player.picture_upload_blocked is False
    assert stored_names(pictures_on) == set()
    [event] = _events(AuditAction.PLAYER_PICTURE_REMOVE)
    assert event.actor_user_id == moderator.pk
    assert event.after == {
        "fields": ["picture"],
        "by": "moderator",
        "report_id": report.pk,
        "upload_blocked": False,
    }
    closes = _events(AuditAction.PICTURE_REPORT_CLOSE)
    assert {close.target_object_id for close in closes} == {
        str(report.pk),
        str(second.pk),
    }
    assert all(
        close.after is not None and close.after["rule"] == "moderator_removed"
        for close in closes
    )
    [email] = mailoutbox
    assert email.to == [player.account.email]
    assert player.public_code in email.body
    assert "upload a new profile picture" in email.body


def test_a_moderator_may_block_further_uploads(
    pictures_on: InMemoryStorage,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    player = _with_picture()
    report = _report(player)

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_picture(
            report=report, moderator=_moderator(), block_uploads=True
        )

    player.refresh_from_db()
    assert player.picture_upload_blocked is True
    assert not may_upload(player)
    [email] = mailoutbox
    assert "no longer upload" in email.body


def test_the_email_names_no_reporter_or_reason(
    pictures_on: InMemoryStorage,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    player = _with_picture()
    report = _report(player)

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_picture(report=report, moderator=_moderator())

    [email] = mailoutbox
    [(html, _)] = email.alternatives
    assert report.reporter.email not in email.body + str(html)
    assert "sexual" not in (email.body + str(html)).lower()


def test_a_replaced_picture_is_not_removed_from_an_old_report(
    pictures_on: InMemoryStorage,
) -> None:
    player = _with_picture()
    report = _report(player)
    # The report is closed by the replace, but a moderator still has it open.
    set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))

    with pytest.raises(PictureChanged):
        moderator_remove_picture(report=report, moderator=_moderator())

    player.refresh_from_db()
    assert player.picture_key != ""


def test_only_a_moderator_removes_a_picture(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    report = _report(player)
    staff: User = UserFactory.create(is_staff=True)

    with pytest.raises(NotAllowedToRemove):
        moderator_remove_picture(report=report, moderator=staff)

    player.refresh_from_db()
    assert player.picture_key != ""


def test_an_inactive_moderator_cannot_remove(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()
    report = _report(player)
    moderator = _moderator()
    User.objects.filter(pk=moderator.pk).update(is_active=False)

    with pytest.raises(NotAllowedToRemove):
        moderator_remove_picture(report=report, moderator=moderator)


# Deleting objects.


def test_a_failed_delete_is_kept_and_retried(
    pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    PictureDeletion.objects.create(key="c" * 32)

    def fail(key: str) -> None:
        raise OSError("made-up storage failure")

    monkeypatch.setattr(pictures, "delete_objects", fail)
    # Raised after the loop so the task retries; the row stays.
    with pytest.raises(pictures.PictureStorageError):
        pictures.delete_removed()
    row = PictureDeletion.objects.get()
    assert row.attempts == 1

    monkeypatch.undo()
    assert pictures.delete_removed() == 1
    assert not PictureDeletion.objects.exists()


def test_the_sweep_deletes_only_old_unnamed_pictures(
    pictures_on: InMemoryStorage,
) -> None:
    named = _with_picture()
    stray_key = "d" * 32
    pictures.save_objects(stray_key, {128: b"x", 512: b"y"})

    # Young: kept.
    assert pictures.sweep_unnamed() == 0
    later = timezone.now() + timedelta(days=1, minutes=1)
    assert pictures.sweep_unnamed(now=later) == 1

    assert {name.split("/")[1] for name in stored_names(pictures_on)} == {
        named.picture_key
    }
    assert pictures.sweep_unnamed(now=later) == 0


def test_the_sweep_with_no_pictures(pictures_on: InMemoryStorage) -> None:
    assert tasks.sweep_profile_pictures() == 0


def test_the_tasks_and_the_beat_entry() -> None:
    from celery.schedules import crontab
    from django.conf import settings

    from config.celery import app as celery_app

    for task in (tasks.delete_removed_pictures, tasks.sweep_profile_pictures):
        assert task.name.startswith("apps.players.tasks.")
        assert celery_app.amqp.router.route({}, task.name)["queue"].name == "default"
    entry = settings.CELERY_BEAT_SCHEDULE["sweep-profile-pictures"]
    assert entry["task"] == tasks.sweep_profile_pictures.name
    assert entry["options"] == {"expire_seconds": 3600}
    assert entry["schedule"] == crontab(hour=4, minute=50)


def test_the_key_never_leaves_the_server(pictures_on: InMemoryStorage) -> None:
    player = _with_picture()

    for event in AuditEvent.objects.all():
        _keys_absent(event, player)
        assert player.picture_key not in json.dumps([event.before, event.after])
