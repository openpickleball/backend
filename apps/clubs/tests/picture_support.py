"""Shared helpers for the Club picture tests (#885). Made-up data only;
Pillow makes every image."""

import json
from typing import Any

import pytest
from django.core.files.storage import InMemoryStorage
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.club_picture_reports import report_club_picture
from apps.clubs.club_pictures import set_club_picture
from apps.clubs.models import Club, ClubPictureReport, ClubPictureReportReason
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import jpeg_upload


@pytest.fixture
def club_pictures_on(
    settings: Settings, picture_storage: InMemoryStorage
) -> InMemoryStorage:
    """Club pictures on, profile pictures off, with a fresh storage."""
    settings.CLUB_PICTURES_ENABLED = True
    settings.PROFILE_PICTURES_ENABLED = False
    return picture_storage


def club_admin(club: Club, *, mfa: bool = True) -> User:
    """An admin of ``club`` with a Player."""
    account: User = UserFactory.create()
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    ClubRoleFactory.create(club=club, account=account)
    return account


def club_with_picture(**kwargs: Any) -> Club:
    """A Club whose picture one of its admins uploaded."""
    club: Club = ClubFactory.create(**kwargs)
    upload(club)
    return club


def upload(club: Club, color: str = "red") -> None:
    """Upload a picture as a new admin of ``club``, and read ``club`` again."""
    set_club_picture(club.pk, actor=club_admin(club), file=jpeg_upload(color))
    club.refresh_from_db()


def picture_report(
    club: Club, reason: ClubPictureReportReason = ClubPictureReportReason.OTHER
) -> ClubPictureReport:
    """A new player's open report of the Club's picture."""
    reporter = PlayerFactory.create().account
    return report_club_picture(club.pk, actor=reporter, reason=reason)


def picture_objects(club: Club) -> set[str]:
    """The names of the Club's stored objects."""
    return {f"pictures/{club.picture_key}/{size}.webp" for size in (128, 512)}


def events(*actions: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action__in=actions).order_by("pk"))


def after(event: AuditEvent) -> dict[str, Any]:
    """The event's ``after`` values."""
    assert isinstance(event.after, dict)
    return event.after


def assert_no_picture_value(*values: str) -> None:
    """No Audit Event holds any of ``values`` (a key or a version)."""
    assert all(len(value) == 32 for value in values)
    for event in AuditEvent.objects.all():
        text = json.dumps([event.before, event.after, event.reason])
        for value in values:
            assert value not in text
