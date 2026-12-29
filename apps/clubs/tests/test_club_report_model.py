"""The Club Report model and the moderation fields of a Club (#888).

One open report per Account and Club, enforced by the database. A
report's text never names the Club or the reporter. A full save of a Club
never writes the two moderation fields, and a new Club starts shown with
its name unlocked. The Moderator group may view Clubs and their reports.
Made-up data only.
"""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club, ClubReport, ClubReportReason
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubReportFactory,
    taken_down_club,
)
from apps.matches.permissions import MODERATOR_GROUP, MODERATOR_PERMISSIONS

pytestmark = pytest.mark.django_db


def test_the_reasons_are_the_five_decided() -> None:
    assert set(ClubReportReason.values) == {
        "pretends_to_be_another_club",
        "duplicate",
        "offensive_name",
        "not_a_real_club",
        "other",
    }


def test_two_open_reports_by_one_account_are_refused_by_the_database() -> None:
    report = ClubReportFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        ClubReportFactory.create(club=report.club, reporter=report.reporter)


def test_a_closed_report_allows_a_new_open_one() -> None:
    report = ClubReportFactory.create(closed_at=timezone.now())

    ClubReportFactory.create(club=report.club, reporter=report.reporter)

    assert ClubReport.objects.count() == 2


def test_an_unknown_reason_is_refused_by_the_database() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        ClubReportFactory.create(reason="made_up_reason")


def test_an_unknown_reason_message_does_not_echo_it() -> None:
    report = ClubReport(
        club=ClubFactory.create(),
        reporter=UserFactory.create(),
        reason="made-up-MARKER",
    )

    with pytest.raises(ValidationError) as caught:
        report.full_clean()

    assert "MARKER" not in str(caught.value)


def test_str_names_no_club_or_reporter() -> None:
    club = ClubFactory.create(name="Made-up Club Name")
    report = ClubReportFactory.create(club=club)

    assert str(report) == f"Club report {report.pk}"


def test_a_club_with_a_report_cannot_be_deleted() -> None:
    report = ClubReportFactory.create()

    with pytest.raises(ProtectedError):
        report.club.delete()


def test_the_moderator_group_may_view_clubs_and_reports_and_moderate() -> None:
    group = Group.objects.get(name=MODERATOR_GROUP)

    codes = {
        f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.all()
    }

    added = {"clubs.moderate_club", "clubs.view_club", "clubs.view_clubreport"}
    assert added <= codes
    assert added <= set(MODERATOR_PERMISSIONS)


def test_a_new_club_is_shown_with_its_name_unlocked() -> None:
    club = ClubFactory.create()

    club.refresh_from_db()
    assert club.taken_down_at is None
    assert club.name_locked is False


@pytest.mark.parametrize(
    "values", [{"taken_down_at": timezone.now()}, {"name_locked": True}]
)
def test_a_new_club_cannot_start_moderated(values: dict[str, object]) -> None:
    club = Club(name="Made-up Club", **values)

    with pytest.raises(ValueError, match="club_moderation"):
        club.save()

    assert not Club.objects.exists()


def test_a_stale_full_save_does_not_put_a_club_back_or_unlock_it() -> None:
    stale = ClubFactory.create()
    now = timezone.now()
    Club.objects.filter(pk=stale.pk).update(taken_down_at=now, name_locked=True)
    stale.city = "Made-up City"

    stale.save()

    stored = Club.objects.get(pk=stale.pk)
    assert stored.city == "Made-up City"
    assert stored.taken_down_at == now
    assert stored.name_locked is True


def test_a_full_save_leaves_a_deferred_field_alone() -> None:
    club = ClubFactory.create(name="Made-up Club")
    partial = Club.objects.defer("name").get(pk=club.pk)
    Club.objects.filter(pk=club.pk).update(name="Made-up New Name")

    partial.save()

    club.refresh_from_db()
    assert club.name == "Made-up New Name"


def test_the_taken_down_factory_makes_one() -> None:
    assert taken_down_club().taken_down_at is not None
