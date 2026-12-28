"""The Club picture fields and the Club Picture Report model (#885).

One open report per Account and Club, enforced by the database. A full
save of a Club never writes the picture fields, so an old instance cannot
bring back a removed picture. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import (
    CLUB_PICTURE_FIELDS,
    Club,
    ClubPictureReport,
    ClubPictureReportReason,
)
from apps.clubs.tests.factories import ClubFactory, ClubPictureReportFactory
from apps.matches.permissions import MODERATOR_GROUP, MODERATOR_PERMISSIONS

pytestmark = pytest.mark.django_db

KEY = "a" * 32
VERSION = "b" * 32
PICTURE = {
    "picture_key": KEY,
    "picture_version": VERSION,
    "picture_upload_blocked": True,
}


def test_the_reasons_are_the_five_decided() -> None:
    assert set(ClubPictureReportReason.values) == {
        "sexual_content",
        "violence_or_hate",
        "not_this_club",
        "shows_a_person",
        "other",
    }


def test_two_open_reports_by_one_account_are_refused_by_the_database() -> None:
    report = ClubPictureReportFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        ClubPictureReportFactory.create(club=report.club, reporter=report.reporter)


def test_a_closed_report_allows_a_new_open_one() -> None:
    report = ClubPictureReportFactory.create(closed_at=timezone.now())
    assert report.is_open is False

    again = ClubPictureReportFactory.create(club=report.club, reporter=report.reporter)

    assert again.is_open is True


def test_an_unknown_reason_is_refused_by_the_database() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        ClubPictureReportFactory.create(reason="made_up_reason")


def test_an_unknown_reason_message_does_not_echo_it() -> None:
    report = ClubPictureReport(
        club=ClubFactory.create(),
        reporter=UserFactory.create(),
        reason="made-up-MARKER",
        picture_version=VERSION,
    )

    with pytest.raises(ValidationError) as caught:
        report.full_clean()

    assert "MARKER" not in str(caught.value)


def test_str_names_no_club_or_reporter() -> None:
    report = ClubPictureReportFactory.create()

    assert str(report) == f"Club picture report {report.pk}"


def test_a_club_with_a_picture_report_cannot_be_deleted() -> None:
    report = ClubPictureReportFactory.create()

    with pytest.raises(ProtectedError):
        report.club.delete()


def test_the_moderator_group_may_view_club_picture_reports() -> None:
    group = Group.objects.get(name=MODERATOR_GROUP)

    assert group.permissions.filter(
        content_type__app_label="clubs", codename="view_clubpicturereport"
    ).exists()
    assert "clubs.view_clubpicturereport" in MODERATOR_PERMISSIONS
    assert ClubPictureReport._meta.default_permissions == ("view",)


def test_a_new_club_has_no_picture() -> None:
    club = ClubFactory.create()

    club.refresh_from_db()
    assert club.picture_key == ""
    assert club.picture_version == ""
    assert club.picture_upload_blocked is False


@pytest.mark.parametrize("name", CLUB_PICTURE_FIELDS)
def test_a_copy_of_a_club_cannot_keep_its_picture(name: str) -> None:
    club = Club(name="Made-up Club", **{name: PICTURE[name]})

    with pytest.raises(ValueError, match="club_pictures"):
        club.save()

    assert not Club.objects.exists()


def test_a_stale_full_save_does_not_bring_a_picture_back() -> None:
    stale = ClubFactory.create()
    Club.objects.filter(pk=stale.pk).update(**PICTURE)
    stale.city = "Made-up City"

    stale.save()

    stored = Club.objects.filter(pk=stale.pk).values("city", *CLUB_PICTURE_FIELDS)
    assert stored.get() == {"city": "Made-up City", **PICTURE}


def test_the_database_fills_the_new_columns() -> None:
    # The release before this one inserts Clubs without the new columns
    # while a deploy rolls out.
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO clubs_club (public_code, name, city, region)"
            " VALUES ('C-ZZZZ-ZZZZ', 'Made-up Club', '', '') RETURNING id"
        )
        row = cursor.fetchone()
    stored = Club.objects.filter(pk=row[0]).values_list(*CLUB_PICTURE_FIELDS)
    assert list(stored) == [("", "", False)]
