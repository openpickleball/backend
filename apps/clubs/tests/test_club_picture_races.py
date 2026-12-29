"""A Club picture change and a moderator's action at the same moment (#885,
ADR 0172): an upload that waited for a take down stores nothing, and a
moderator's removal and a report never miss each other.

Real transactions on two connections, each order certain, as in
``test_club_take_down_races``. Made-up data only.
"""

from collections.abc import Callable

import pytest
from django.core.files.storage import InMemoryStorage

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.club_moderation import take_down_club
from apps.clubs.club_picture_reports import (
    ClubPictureReportExists,
    ClubPictureReportRefused,
    report_club_picture,
)
from apps.clubs.club_pictures import moderator_remove_club_picture, set_club_picture
from apps.clubs.models import Club, ClubPictureReport, ClubPictureReportReason
from apps.clubs.self_service import Conflict
from apps.clubs.tests.factories import ClubFactory, ClubPictureReportFactory
from apps.clubs.tests.picture_support import (
    club_admin,
    club_pictures_on,
    club_with_picture,
    picture_objects,
)
from apps.clubs.tests.test_club_take_down_races import _run_in_turn
from apps.players.pictures import ReportClosed, sweep_unnamed
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    stored_names,
)
from config.conflicts import ConflictCode

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db(transaction=True)

Change = Callable[[], object]


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def _moderator() -> User:
    # A superuser: the flush between these tests empties the group's
    # permissions.
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _take_down(club: Club) -> Change:
    actor = _moderator()
    return lambda: take_down_club(club.pk, actor=actor, reason="Made-up reason.")


def _upload(club: Club) -> Change:
    actor = club_admin(club)
    return lambda: set_club_picture(club.pk, actor=actor, file=jpeg_upload("blue"))


def _report(club: Club) -> Change:
    actor = PlayerFactory.create().account
    return lambda: report_club_picture(
        club.pk, actor=actor, reason=ClubPictureReportReason.OTHER
    )


def _remove(report: ClubPictureReport, *, block: bool = False) -> Change:
    actor = _moderator()
    return lambda: moderator_remove_club_picture(
        report=report, moderator=actor, block_uploads=block
    )


def _in_turn(first: Change, second: Change) -> list[object]:
    """What ``second`` returned or raised, once it waited for ``first``."""
    outcome: list[object] = []

    def run() -> None:
        try:
            outcome.append(second())
        except (
            Conflict,
            ClubPictureReportExists,
            ClubPictureReportRefused,
            ReportClosed,
        ) as error:
            outcome.append(error)

    assert _run_in_turn(first, second=run) is None
    return outcome


def test_an_upload_that_waited_for_the_take_down_stores_nothing(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = ClubFactory.create()
    upload = _upload(club)

    [error] = _in_turn(_take_down(club), upload)

    assert isinstance(error, Conflict)
    assert error.code == ConflictCode.CLUB_TAKEN_DOWN
    club.refresh_from_db()
    assert club.picture_key == ""
    assert stored_names(club_pictures_on) == set()


def test_a_take_down_that_waited_for_an_upload_keeps_the_picture(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = ClubFactory.create()
    take_down = _take_down(club)

    assert _in_turn(_upload(club), take_down) == [True]

    club.refresh_from_db()
    assert club.taken_down_at is not None
    assert stored_names(club_pictures_on) == picture_objects(club)
    assert sweep_unnamed() == 0


def test_an_upload_that_waited_for_a_block_stores_nothing(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = ClubPictureReportFactory.create(club=club)
    upload = _upload(club)

    [error] = _in_turn(_remove(report, block=True), upload)

    assert isinstance(error, Conflict)
    assert error.code == ConflictCode.PICTURE_UPLOAD_BLOCKED
    club.refresh_from_db()
    assert club.picture_key == ""


def test_a_report_that_waited_for_the_removal_is_refused(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = ClubPictureReportFactory.create(club=club)
    second = _report(club)

    [error] = _in_turn(_remove(report), second)

    assert isinstance(error, ClubPictureReportRefused)
    assert ClubPictureReport.objects.filter(closed_at__isnull=True).count() == 0


def test_a_removal_that_waited_for_a_report_closes_it(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = ClubPictureReportFactory.create(club=club)
    remove = _remove(report)

    assert _in_turn(_report(club), remove) == [True]

    assert ClubPictureReport.objects.count() == 2
    assert not ClubPictureReport.objects.filter(closed_at__isnull=True).exists()


def test_two_reports_by_one_account_at_once_store_one(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    report = _report(club)

    [error] = _in_turn(report, report)

    assert isinstance(error, ClubPictureReportExists)
    assert ClubPictureReport.objects.count() == 1


def test_two_removals_at_once_act_once(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    first = ClubPictureReportFactory.create(club=club)
    second = ClubPictureReportFactory.create(club=club)

    [error] = _in_turn(_remove(first), _remove(second))

    assert isinstance(error, ReportClosed)
