"""The Club Picture Report admin (#885, ADR 0172).

A member of the real Moderator group sees an open report and the Club's
current picture, removes it, may block further uploads, and closes a report
with a typed reason. One who is also an admin of the Club sees and does none
of it. No page shows a key or a version, or names the reporter. Made-up data
only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.core.files.storage import InMemoryStorage
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import admin as clubs_admin
from apps.clubs.club_pictures import moderator_remove_club_picture
from apps.clubs.club_reports import NotAllowedToModerate
from apps.clubs.models import Club, ClubPictureReport
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubPictureReportFactory,
    ClubRoleFactory,
)
from apps.clubs.tests.moderators import moderator
from apps.clubs.tests.picture_support import (
    club_admin,
    club_pictures_on,
    club_with_picture,
    picture_objects,
    picture_report,
    upload,
)
from apps.clubs.tests.test_club_moderation_admin import (
    _club_page,
    _delete_page,
    _delete_selected,
    _without_tokens,
)
from apps.players import pictures
from apps.players.tests.picture_support import picture_storage, stored_names

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db

REASON = "Made-up moderator reason."
REPORTS = "admin:clubs_clubpicturereport_changelist"
CHANGE = "admin:clubs_clubpicturereport_change"
PICTURE = "admin:clubs_clubpicturereport_picture"
REMOVE = "remove_selected"
BLOCK = "remove_and_block_selected"
CLOSE = "close_selected"


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture
def client() -> Client:
    return _client(moderator())


def _club_admin_client(club: Club, superuser: bool) -> Client:
    account = (
        UserFactory.create(is_staff=True, is_superuser=True)
        if superuser
        else moderator()
    )
    ClubRoleFactory.create(club=club, account=account)
    return _client(account)


def _act(
    client: Client, action: str, *reports: ClubPictureReport, **data: str
) -> list[str]:
    response = client.post(
        reverse(REPORTS),
        {
            "action": action,
            "_selected_action": [str(report.pk) for report in reports],
            **data,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _picture(client: Client, report: ClubPictureReport) -> Any:
    return client.get(reverse(PICTURE, args=[report.pk]))


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("taken_down", [True, False])
def test_a_moderator_sees_the_report_and_the_current_picture(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    client: Client,
    enabled: bool,
    taken_down: bool,
) -> None:
    club = club_with_picture(name="Made-up Rude Club")
    report = picture_report(club)
    # The current picture, not the one that was reported.
    upload(club, "blue")
    if taken_down:
        Club.objects.filter(pk=club.pk).update(taken_down_at=timezone.now())
    settings.CLUB_PICTURES_ENABLED = enabled

    page = client.get(reverse(CHANGE, args=[report.pk])).content.decode()
    listing = client.get(reverse(REPORTS)).content.decode()

    assert club.public_code in page
    assert report.reporter.player.public_code in page
    assert reverse(PICTURE, args=[report.pk]) in page
    for text in (page, listing):
        for hidden in (
            report.reporter.email,
            club.name,
            club.picture_key,
            club.picture_version,
            report.picture_version,
        ):
            assert hidden not in text
    picture = _picture(client, report)
    assert picture.status_code == 200
    assert picture.content == pictures.read_object(club.picture_key, 512)
    assert picture["Content-Type"] == "image/webp"
    assert {"private", "no-store"} <= set(picture["Cache-Control"].split(", "))
    assert picture["X-Content-Type-Options"] == "nosniff"


def test_a_closed_report_or_no_picture_shows_none(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    closed = ClubPictureReportFactory.create(
        club=club_with_picture(), closed_at=timezone.now()
    )
    without = ClubPictureReportFactory.create(club=ClubFactory.create())

    for report in (closed, without):
        page = client.get(reverse(CHANGE, args=[report.pk])).content.decode()
        assert "Not shown: the report is closed or there is no picture." in page
        assert _picture(client, report).status_code == 404
    assert client.post(reverse(PICTURE, args=[closed.pk])).status_code == 405


def test_a_storage_failure_is_503(
    club_pictures_on: InMemoryStorage, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = picture_report(club_with_picture())

    def fail(key: str, size: int) -> bytes:
        raise pictures.PictureStorageError

    monkeypatch.setattr(pictures, "read_object", fail)

    response = _picture(client, report)

    assert response.status_code == 503
    assert response.content.decode() == pictures.STORAGE_FAILED_MESSAGE


def test_staff_who_may_only_view_reports_see_no_picture_or_reporter(
    club_pictures_on: InMemoryStorage,
) -> None:
    report = picture_report(club_with_picture())
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(codename="view_clubpicturereport")
    )
    client = _client(staff)

    page = client.get(reverse(CHANGE, args=[report.pk])).content.decode()

    assert report.reporter.player.public_code not in page
    assert reverse(PICTURE, args=[report.pk]) not in page
    assert _picture(client, report).status_code == 403
    _act(client, REMOVE, report)
    report.refresh_from_db()
    assert report.is_open


def test_a_moderator_removes_a_picture_from_two_reports_at_once(
    club_pictures_on: InMemoryStorage,
    client: Client,
    django_capture_on_commit_callbacks: Any,
) -> None:
    club, kept = club_with_picture(), club_with_picture()
    reports = [picture_report(club), picture_report(club)]

    with django_capture_on_commit_callbacks(execute=True):
        messages = _act(client, REMOVE, *reports)

    assert messages == ["1 picture(s) removed."]
    club.refresh_from_db()
    assert club.picture_key == ""
    assert club.picture_upload_blocked is False
    assert stored_names(club_pictures_on) == picture_objects(kept)
    # The services record their own events: no generic one besides.
    actions = AuditEvent.objects.order_by("-pk").values_list("action", flat=True)[:3]
    assert set(actions) == {
        AuditAction.CLUB_PICTURE_REMOVE,
        AuditAction.CLUB_PICTURE_REPORT_CLOSE,
    }
    assert _act(client, REMOVE, *reports) == [
        "2 closed report(s) skipped: a closed report removes nothing."
    ]


def test_a_moderator_removes_and_blocks(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    club = club_with_picture()

    assert _act(client, BLOCK, picture_report(club)) == ["1 picture(s) removed."]

    club.refresh_from_db()
    assert (club.picture_key, club.picture_upload_blocked) == ("", True)


def test_a_club_with_no_picture_now_can_still_be_blocked(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    club = ClubFactory.create()
    report = ClubPictureReportFactory.create(club=club)

    assert _act(client, REMOVE, report) == [
        f"Report on {club.public_code}: the picture was not removed: the club has "
        "no picture now. Remove and block, or close the report."
    ]
    assert _act(client, BLOCK, report) == [
        "1 club(s) with no picture now: uploads blocked and reports closed."
    ]
    club.refresh_from_db()
    assert club.picture_upload_blocked is True


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (NotAllowedToModerate(), "you may not remove it."),
        (pictures.ReportClosed(), "the report was closed meanwhile."),
        (ClubPictureReport.DoesNotExist(), "the report no longer exists."),
    ],
)
def test_a_report_that_changed_meanwhile_is_skipped(
    club_pictures_on: InMemoryStorage,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    text: str,
) -> None:
    first, second = (
        picture_report(club_with_picture()),
        picture_report(club_with_picture()),
    )
    remove = moderator_remove_club_picture

    def changed(**kwargs: Any) -> bool:
        if kwargs["report"].pk == first.pk:
            raise error
        return remove(**kwargs)

    monkeypatch.setattr(clubs_admin, "moderator_remove_club_picture", changed)

    assert _act(client, REMOVE, first, second) == [
        f"Report on {first.club.public_code}: the picture was not removed: {text}",
        "1 picture(s) removed.",
    ]


def test_a_moderator_closes_a_report_with_a_reason(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    club = club_with_picture()
    report = picture_report(club)

    assert _act(client, CLOSE, report, reason=" ") == [
        "Give a reason to close reports."
    ]
    assert _act(client, CLOSE, report, reason=REASON) == ["1 report(s) closed."]

    report.refresh_from_db()
    assert not report.is_open
    assert stored_names(club_pictures_on) == picture_objects(club)


def test_reports_are_read_only_with_no_lookup_on_the_reporter(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    report = picture_report(club_with_picture())

    change = reverse(CHANGE, args=[report.pk])
    assert client.post(change, {"reason": "other"}).status_code == 403
    add = reverse("admin:clubs_clubpicturereport_add")
    assert client.get(add).status_code == 403
    delete = reverse("admin:clubs_clubpicturereport_delete", args=[report.pk])
    assert client.get(delete).status_code == 403
    for lookup in ("reporter", "reporter__id__exact", "reporter__email"):
        response = client.get(reverse(REPORTS), {lookup: str(report.reporter_id)})
        assert response.status_code == 400


# A moderator who is an admin of the Club


@pytest.mark.parametrize("superuser", [False, True])
def test_an_admin_of_the_club_sees_and_does_nothing(
    club_pictures_on: InMemoryStorage, superuser: bool
) -> None:
    club = club_with_picture()
    report = picture_report(club)
    elsewhere = picture_report(club_with_picture())
    client = _club_admin_client(club, superuser)

    listed = client.get(reverse(REPORTS)).context["cl"].result_list

    assert [row.pk for row in listed] == [elsewhere.pk]
    # Django sends an unknown row back to the index.
    assert client.get(reverse(CHANGE, args=[report.pk])).status_code == 302
    assert _picture(client, report).status_code == 404
    for action in (REMOVE, BLOCK, CLOSE):
        _act(client, action, report, reason=REASON)
    report.refresh_from_db()
    assert report.is_open
    assert picture_objects(club) <= stored_names(club_pictures_on)


@pytest.mark.parametrize("read", [_delete_page, _delete_selected, _club_page])
def test_no_page_tells_an_admin_of_the_club_that_a_report_exists(
    club_pictures_on: InMemoryStorage,
    read: Callable[[Client, Club], tuple[int, str]],
) -> None:
    club = club_with_picture()
    client = _club_admin_client(club, superuser=True)
    before = _without_tokens(read(client, club))

    picture_report(club)

    assert _without_tokens(read(client, club)) == before


# The Club page


def test_the_club_page_shows_only_whether_there_is_a_picture(
    club_pictures_on: InMemoryStorage, client: Client
) -> None:
    club = club_with_picture()
    club_admin(club)

    page = client.get(reverse("admin:clubs_club_change", args=[club.pk]))

    text = page.content.decode()
    assert "Has a picture" in text
    assert "Picture upload blocked" in text
    assert club.picture_key not in text
    assert club.picture_version not in text


def test_a_form_save_changes_no_picture(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    staff = _client(UserFactory.create(is_staff=True, is_superuser=True))

    response = staff.post(
        reverse("admin:clubs_club_change", args=[club.pk]),
        {
            "city": "Made-up City",
            "region": "",
            "picture_key": "a" * 32,
            "picture_version": "b" * 32,
            "picture_upload_blocked": "on",
            "roles-TOTAL_FORMS": "0",
            "roles-INITIAL_FORMS": "0",
            "roles-MIN_NUM_FORMS": "0",
            "roles-MAX_NUM_FORMS": "1000",
        },
    )

    assert response.status_code == 302
    key = club.picture_key
    club.refresh_from_db()
    assert club.city == "Made-up City"
    assert (club.picture_key, club.picture_upload_blocked) == (key, False)
