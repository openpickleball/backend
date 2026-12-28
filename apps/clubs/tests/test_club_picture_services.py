"""Setting and removing a Club's picture, and the sweep (#885, ADR 0172).

Only an admin of the Club with two-factor authentication sets or removes
it. A removal works whatever the switch and while the Club is taken down.
The sweep keeps every picture a Player or a Club names. Made-up data only.
"""

import io
from datetime import timedelta
from typing import Any

import pytest
from django.core.files.storage import InMemoryStorage
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import club_pictures
from apps.clubs.club_pictures import (
    PICTURE_UPLOAD_BLOCKED_MESSAGE,
    ClubPicturesDisabled,
    picture_shown,
    picture_url,
    remove_club_picture,
    set_club_picture,
)
from apps.clubs.club_self_service import CLUB_TAKEN_DOWN_MESSAGE
from apps.clubs.models import Club, ClubRole
from apps.clubs.self_service import Conflict, NotFound
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubPictureReportFactory,
    OrganizerMemberFactory,
    taken_down_club,
)
from apps.clubs.tests.picture_support import (
    assert_no_picture_value,
    club_admin,
    club_pictures_on,
    club_with_picture,
    events,
    picture_objects,
    upload,
)
from apps.players import pictures
from apps.players.models import PictureDeletion, Player
from apps.players.pictures import (
    PictureRefused,
    object_name,
    process_upload,
    sweep_unnamed,
)
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    stored_names,
)
from config.conflicts import ConflictCode

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db


@pytest.fixture
def _no_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused upload never costs a decode."""

    def fail(file: Any) -> None:
        raise AssertionError("the file was decoded")

    monkeypatch.setattr(club_pictures, "process_upload", fail)


# Setting


def test_an_admin_sets_a_picture(club_pictures_on: InMemoryStorage) -> None:
    club = ClubFactory.create()
    actor = club_admin(club)

    set_club_picture(club.pk, actor=actor, file=jpeg_upload())

    club.refresh_from_db()
    assert len(club.picture_key) == len(club.picture_version) == 32
    assert club.picture_key != club.picture_version
    assert stored_names(club_pictures_on) == picture_objects(club)
    [event] = events(AuditAction.CLUB_PICTURE_SET)
    assert event.after == {"fields": ["picture"], "replaced": False}
    assert not event.before
    assert event.actor_user_id == actor.pk
    assert event.target_object_id == str(club.pk)
    assert_no_picture_value(club.picture_key, club.picture_version)


def test_a_replace_deletes_the_old_objects_after_commit(
    club_pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    club = club_with_picture()
    old_key, old_version = club.picture_key, club.picture_version

    with django_capture_on_commit_callbacks(execute=True):
        upload(club, "blue")

    assert club.picture_key != old_key
    assert club.picture_version != old_version
    assert stored_names(club_pictures_on) == picture_objects(club)
    assert not PictureDeletion.objects.exists()
    assert events(AuditAction.CLUB_PICTURE_SET)[-1].after == {
        "fields": ["picture"],
        "replaced": True,
    }
    assert_no_picture_value(old_key, old_version, club.picture_key)


def test_a_replace_leaves_reports_open(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    report = ClubPictureReportFactory.create(club=club)

    upload(club)

    report.refresh_from_db()
    assert report.is_open


def _outsider(club: Club) -> User:
    account: User = UserFactory.create()
    enroll_totp(account)
    return account


def _admin_without_mfa(club: Club) -> User:
    return club_admin(club, mfa=False)


def _admin_of_another_club(club: Club) -> User:
    return club_admin(ClubFactory.create())


def _inactive_admin(club: Club) -> User:
    account = club_admin(club)
    User.objects.filter(pk=account.pk).update(is_active=False)
    account.refresh_from_db()
    return account


def _match_manager(club: Club) -> User:
    account = _outsider(club)
    OrganizerMemberFactory.create(account=account, role="match_manager")
    return account


NOT_ADMINS = [
    _outsider,
    _admin_without_mfa,
    _admin_of_another_club,
    _inactive_admin,
    _match_manager,
]


@pytest.mark.usefixtures("_no_decoding")
@pytest.mark.parametrize("make", NOT_ADMINS)
@pytest.mark.parametrize("taken_down", [False, True])
def test_nobody_else_sets_a_picture(
    club_pictures_on: InMemoryStorage, make: Any, taken_down: bool
) -> None:
    club = taken_down_club() if taken_down else ClubFactory.create()

    with pytest.raises(NotFound):
        set_club_picture(club.pk, actor=make(club), file=jpeg_upload())

    club.refresh_from_db()
    assert club.picture_key == ""
    assert stored_names(club_pictures_on) == set()


@pytest.mark.usefixtures("_no_decoding")
def test_an_unknown_club_is_not_found(club_pictures_on: InMemoryStorage) -> None:
    club = ClubFactory.create()

    with pytest.raises(NotFound):
        set_club_picture(club.pk + 1000, actor=club_admin(club), file=jpeg_upload())


def test_an_admin_removed_during_the_decode_sets_nothing(
    club_pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = ClubFactory.create()
    actor = club_admin(club)

    def slow(file: Any) -> dict[int, bytes]:
        ClubRole.objects.filter(club=club).delete()
        return process_upload(file)

    monkeypatch.setattr(club_pictures, "process_upload", slow)

    with pytest.raises(NotFound):
        set_club_picture(club.pk, actor=actor, file=jpeg_upload())

    club.refresh_from_db()
    assert club.picture_key == ""
    assert stored_names(club_pictures_on) == set()


@pytest.mark.parametrize(
    ("values", "code", "message"),
    [
        (
            {"taken_down_at": timezone.now()},
            ConflictCode.CLUB_TAKEN_DOWN,
            CLUB_TAKEN_DOWN_MESSAGE,
        ),
        (
            {"picture_upload_blocked": True},
            ConflictCode.PICTURE_UPLOAD_BLOCKED,
            PICTURE_UPLOAD_BLOCKED_MESSAGE,
        ),
    ],
)
@pytest.mark.parametrize("during_the_decode", [False, True])
def test_a_taken_down_or_blocked_club_takes_no_picture(
    club_pictures_on: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, Any],
    code: ConflictCode,
    message: str,
    during_the_decode: bool,
) -> None:
    club = ClubFactory.create()
    actor = club_admin(club)

    def slow(file: Any) -> dict[int, bytes]:
        assert during_the_decode, "the file was decoded"
        Club.objects.filter(pk=club.pk).update(**values)
        return process_upload(file)

    monkeypatch.setattr(club_pictures, "process_upload", slow)
    if not during_the_decode:
        Club.objects.filter(pk=club.pk).update(**values)

    with pytest.raises(Conflict) as caught:
        set_club_picture(club.pk, actor=actor, file=jpeg_upload())

    assert caught.value.code == code
    assert str(caught.value) == message
    club.refresh_from_db()
    assert club.picture_key == ""
    assert stored_names(club_pictures_on) == set()
    assert not AuditEvent.objects.exists()


@pytest.mark.usefixtures("_no_decoding")
def test_no_picture_is_set_while_the_switch_is_off(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    settings.CLUB_PICTURES_ENABLED = False
    settings.PROFILE_PICTURES_ENABLED = True
    club = ClubFactory.create()

    with pytest.raises(ClubPicturesDisabled):
        set_club_picture(club.pk, actor=club_admin(club), file=jpeg_upload())


def test_a_refused_file_stores_nothing(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    before = stored_names(club_pictures_on)

    with pytest.raises(PictureRefused):
        set_club_picture(
            club.pk, actor=club_admin(club), file=io.BytesIO(b"plain text")
        )

    assert stored_names(club_pictures_on) == before
    key = club.picture_key
    club.refresh_from_db()
    assert club.picture_key == key


def test_a_failed_transaction_deletes_the_new_objects(
    club_pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**kwargs: Any) -> None:
        raise RuntimeError("the event failed")

    club = club_with_picture()
    before = stored_names(club_pictures_on)
    monkeypatch.setattr(club_pictures, "record_event", fail)

    with pytest.raises(RuntimeError, match="the event failed"):
        set_club_picture(club.pk, actor=club_admin(club), file=jpeg_upload())

    assert stored_names(club_pictures_on) == before


# Showing


def test_a_picture_is_shown_while_the_switch_is_on(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    club = club_with_picture()

    assert picture_shown(club) is True
    assert picture_shown(ClubFactory.create()) is False
    assert picture_url(club, 128) == (
        f"/api/v1/clubs/{club.public_code}/picture/{club.picture_version}/128"
    )
    settings.CLUB_PICTURES_ENABLED = False
    settings.PROFILE_PICTURES_ENABLED = True
    assert picture_shown(club) is False


# Removing


@pytest.mark.parametrize(
    "values",
    [{}, {"taken_down_at": timezone.now()}, {"picture_upload_blocked": True}],
)
@pytest.mark.parametrize("enabled", [True, False])
def test_an_admin_removes_the_picture(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
    values: dict[str, Any],
    enabled: bool,
) -> None:
    club = club_with_picture()
    key, version = club.picture_key, club.picture_version
    actor = club_admin(club)
    Club.objects.filter(pk=club.pk).update(**values)
    settings.CLUB_PICTURES_ENABLED = enabled
    report = ClubPictureReportFactory.create(club=club)

    with django_capture_on_commit_callbacks(execute=True):
        assert remove_club_picture(club.pk, actor=actor) is True

    club.refresh_from_db()
    assert (club.picture_key, club.picture_version) == ("", "")
    assert stored_names(club_pictures_on) == set()
    [event] = events(AuditAction.CLUB_PICTURE_REMOVE)
    assert event.after == {"fields": ["picture"], "by": "admin"}
    assert event.actor_user_id == actor.pk
    assert_no_picture_value(key, version)
    report.refresh_from_db()
    assert report.is_open


def test_removing_no_picture_writes_nothing(club_pictures_on: InMemoryStorage) -> None:
    club = ClubFactory.create()

    assert remove_club_picture(club.pk, actor=club_admin(club)) is False

    assert not AuditEvent.objects.exists()
    assert not PictureDeletion.objects.exists()


@pytest.mark.parametrize("make", NOT_ADMINS)
def test_nobody_else_removes_the_picture(
    club_pictures_on: InMemoryStorage, make: Any
) -> None:
    club = club_with_picture()

    with pytest.raises(NotFound):
        remove_club_picture(club.pk, actor=make(club))

    assert Club.objects.get(pk=club.pk).picture_key == club.picture_key
    assert stored_names(club_pictures_on) == picture_objects(club)


# The sweep


@pytest.mark.parametrize("enabled", [True, False])
def test_the_sweep_keeps_every_named_picture(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    kept = club_with_picture()
    taken_down = club_with_picture()
    Club.objects.filter(pk=taken_down.pk).update(taken_down_at=timezone.now())
    deleted_club = club_with_picture()
    ClubRole.objects.filter(club=deleted_club).delete()
    deleted_club.delete()
    replaced = club_with_picture()
    old_key = replaced.picture_key
    upload(replaced)
    # As if both the deletion task and its row were lost.
    PictureDeletion.objects.all().delete()
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(picture_key="c" * 32)
    unnamed = "d" * 32
    for key in ("c" * 32, unnamed):
        pictures.save_objects(key, {128: b"made-up", 512: b"made-up"})
    settings.CLUB_PICTURES_ENABLED = enabled
    everything = stored_names(club_pictures_on)

    # Everything is younger than a day: an upload may be under way.
    assert sweep_unnamed() == 0
    assert stored_names(club_pictures_on) == everything

    assert sweep_unnamed(timezone.now() + timedelta(days=2)) == 3

    assert stored_names(club_pictures_on) == (
        picture_objects(kept)
        | picture_objects(taken_down)
        | picture_objects(replaced)
        | {object_name("c" * 32, size) for size in (128, 512)}
    )
    assert not stored_names(club_pictures_on) & {
        object_name(key, 512) for key in (old_key, unnamed, deleted_club.picture_key)
    }
