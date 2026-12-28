"""Notices and admin pages about a Club's picture say only what is true, and
no admin lookup finds out its storage key or version (#885, ADR 0172).
Made-up data only."""

from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.core.files.storage import InMemoryStorage
from django.core.mail import EmailMultiAlternatives
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.club_moderation import take_down_club
from apps.clubs.club_pictures import moderator_remove_club_picture
from apps.clubs.tests.moderators import moderator
from apps.clubs.tests.picture_support import (
    club_pictures_on,
    club_with_picture,
    picture_report,
)
from apps.players.tests.picture_support import picture_storage

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db

REASON = "Made-up moderator reason."


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.mark.parametrize("why", ["taken down", "switch off"])
def test_a_removal_notice_does_not_promise_an_upload(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    mailoutbox: list[EmailMultiAlternatives],
    django_capture_on_commit_callbacks: Any,
    why: str,
) -> None:
    club = club_with_picture()
    report = picture_report(club)
    actor = moderator()
    if why == "taken down":
        take_down_club(club.pk, actor=actor, reason=REASON)
    else:
        settings.CLUB_PICTURES_ENABLED = False

    with django_capture_on_commit_callbacks(execute=True):
        moderator_remove_club_picture(report=report, moderator=actor)

    [mail] = mailoutbox
    assert "removed the picture of club" in str(mail.body)
    assert "upload" not in f"{mail.body} {mail.alternatives}"


def test_a_take_down_notice_says_what_the_admins_cannot_do(
    club_pictures_on: InMemoryStorage,
    mailoutbox: list[EmailMultiAlternatives],
    django_capture_on_commit_callbacks: Any,
) -> None:
    club = club_with_picture()

    with django_capture_on_commit_callbacks(execute=True):
        take_down_club(club.pk, actor=moderator(), reason=REASON)

    [mail] = mailoutbox
    # They can still remove the picture, so not "cannot change it".
    assert "cannot change it or" not in str(mail.body)
    assert "they cannot change its details, upload a picture, or add an admin" in str(
        mail.body
    )


@pytest.mark.parametrize(
    ("page", "permission", "field"),
    [
        ("club", "view_club", "picture_key"),
        ("club", "view_club", "picture_version"),
        ("clubpicturereport", "view_clubpicturereport", "picture_version"),
    ],
)
def test_no_admin_lookup_finds_a_key_or_a_version(
    club_pictures_on: InMemoryStorage, page: str, permission: str, field: str
) -> None:
    picture_report(club_with_picture())
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(Permission.objects.get(codename=permission))
    client = _client(staff)
    url = reverse(f"admin:clubs_{page}_changelist")

    for lookup in (field, f"{field}__startswith", f"{field}__gt"):
        assert client.get(url, {lookup: "a"}).status_code == 400
    # The other lookups work as before.
    assert client.get(url, {"pk__gt": "0"}).status_code == 200


def test_the_report_page_links_to_the_club_without_wrong_advice(
    club_pictures_on: InMemoryStorage,
) -> None:
    report = picture_report(club_with_picture())

    page = _client(moderator()).get(
        reverse("admin:clubs_clubpicturereport_change", args=[report.pk])
    )

    text = page.content.decode()
    assert reverse("admin:clubs_club_change", args=[report.club_id]) in text
    assert "to rename it or take it down" not in text
