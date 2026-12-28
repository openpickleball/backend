"""The Club and Club Report admin (#888, ADR 0171).

A member of the real Moderator group sees reports, closes them with a
typed reason, and renames, takes down, and puts back a Club. One who is
also an admin of the Club sees no report on it, on any page, and can do
none of it. Nothing shown or recorded names the reporter or holds an
email. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club, ClubReport
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubReportFactory,
    ClubRoleFactory,
    taken_down_club,
)
from apps.clubs.tests.moderators import moderator
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

REASON = "Made-up moderator reason."
OLD_NAME = "Made-up Rude Club"
NEW_NAME = "Made-up Riverside Club"
CLUBS = "admin:clubs_club_changelist"
REPORTS = "admin:clubs_clubreport_changelist"


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create(name=OLD_NAME)
    return made


@pytest.fixture
def client() -> Client:
    return _client(moderator())


@pytest.fixture
def staff_client() -> Client:
    """A superuser with no role at any Club."""
    return _client(UserFactory.create(is_staff=True, is_superuser=True))


def _club_admin_client(club: Club, *, superuser: bool = False) -> Client:
    """A moderator, or a superuser, who is an admin of the Club."""
    account = (
        UserFactory.create(is_staff=True, is_superuser=True)
        if superuser
        else moderator()
    )
    ClubRoleFactory.create(club=club, account=account)
    return _client(account)


def _act(
    client: Client, page: str, action: str, rows: list[Any], **data: str
) -> list[str]:
    response = client.post(
        reverse(page),
        {"action": action, "_selected_action": [str(row.pk) for row in rows], **data},
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _page(client: Client, name: str, *args: object, status: int = 200) -> str:
    response = client.get(reverse(name, args=args))
    assert response.status_code == status
    return str(response.content.decode())


# The Club page and its actions


def test_a_moderator_views_a_club_and_edits_nothing(client: Client, club: Club) -> None:
    ClubRoleFactory.create(club=club)

    page = _page(client, "admin:clubs_club_change", club.pk)

    assert club.public_code in page
    assert "Taken down at" in page
    assert "Name locked" in page
    assert 'name="_save"' not in page
    assert "Club roles" not in page
    for account in User.objects.filter(club_roles__club=club):
        assert account.email not in page
    response = client.post(
        reverse("admin:clubs_club_change", args=[club.pk]), {"city": "Made-up City"}
    )
    assert response.status_code == 403
    assert _page(client, "admin:clubs_club_add", status=403)
    assert _page(client, "admin:clubs_club_delete", club.pk, status=403)


def test_a_moderator_renames_takes_down_and_puts_back(
    client: Client, club: Club
) -> None:
    report = ClubReportFactory.create(club=club)

    assert _act(
        client, CLUBS, "rename_selected", [club], reason=REASON, new_name=NEW_NAME
    ) == [f"{club.public_code} was renamed."]
    club.refresh_from_db()
    assert (club.name, club.name_locked) == (NEW_NAME, True)

    assert _act(client, CLUBS, "take_down_selected", [club], reason=REASON) == [
        "1 club(s) taken down."
    ]
    club.refresh_from_db()
    assert club.taken_down_at is not None
    report.refresh_from_db()
    assert not report.is_open

    assert _act(client, CLUBS, "put_back_selected", [club], reason=REASON) == [
        "1 club(s) put back."
    ]
    club.refresh_from_db()
    assert club.taken_down_at is None

    # The services record their own events: no generic one besides.
    actions = AuditEvent.objects.order_by("pk").values_list("action", "reason")
    assert list(actions) == [
        (AuditAction.CLUB_RENAME, REASON),
        (AuditAction.CLUB_TAKE_DOWN, REASON),
        (AuditAction.CLUB_REPORT_CLOSE, REASON),
        (AuditAction.CLUB_PUT_BACK, REASON),
    ]


@pytest.mark.parametrize(
    "action", ["rename_selected", "take_down_selected", "put_back_selected"]
)
@pytest.mark.parametrize(
    ("reason", "warning"),
    [
        ("  ", "Give a reason to change clubs."),
        ("x" * 1001, "Keep the reason to 1000 characters or fewer."),
    ],
)
def test_an_action_needs_a_reason(
    client: Client, action: str, reason: str, warning: str
) -> None:
    club = taken_down_club(name=OLD_NAME)
    before = Club.objects.filter(pk=club.pk).values().get()

    messages = _act(client, CLUBS, action, [club], reason=reason, new_name=NEW_NAME)

    assert messages == [warning]
    assert Club.objects.filter(pk=club.pk).values().get() == before
    assert not AuditEvent.objects.exists()


def test_a_rename_takes_exactly_one_club(client: Client, club: Club) -> None:
    messages = _act(
        client,
        CLUBS,
        "rename_selected",
        [club, ClubFactory.create()],
        reason=REASON,
        new_name=NEW_NAME,
    )

    assert messages == ["Select one club to rename."]
    assert not Club.objects.filter(name=NEW_NAME).exists()


@pytest.mark.parametrize("name", ["", "   ", "x" * 201])
def test_a_rename_needs_a_good_name(client: Client, club: Club, name: str) -> None:
    (message,) = _act(
        client, CLUBS, "rename_selected", [club], reason=REASON, new_name=name
    )

    assert message.startswith(f"{club.public_code} was not renamed: ")
    assert "x" * 20 not in message
    club.refresh_from_db()
    assert club.name == OLD_NAME


def test_nothing_to_change_says_so(client: Client, club: Club) -> None:
    unchanged = [f"{club.public_code} was not changed: there is nothing to change."]

    assert _act(client, CLUBS, "put_back_selected", [club], reason=REASON) == unchanged
    assert (
        _act(client, CLUBS, "rename_selected", [club], reason=REASON, new_name=OLD_NAME)
        == unchanged
    )


@pytest.mark.parametrize("superuser", [False, True])
@pytest.mark.parametrize(
    "action", ["rename_selected", "take_down_selected", "put_back_selected"]
)
def test_an_admin_of_the_club_can_do_none_of_it(action: str, superuser: bool) -> None:
    club = taken_down_club() if action == "put_back_selected" else ClubFactory.create()
    client = _club_admin_client(club, superuser=superuser)
    before = Club.objects.filter(pk=club.pk).values().get()

    messages = _act(client, CLUBS, action, [club], reason=REASON, new_name=NEW_NAME)

    assert messages == [f"{club.public_code} was not changed: you may not change it."]
    assert Club.objects.filter(pk=club.pk).values().get() == before


def test_staff_who_may_not_moderate_have_no_action(club: Club) -> None:
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="clubs", codename__in=["view_club", "change_club"]
        )
    )
    client = _client(staff)

    assert "take_down_selected" not in _page(client, CLUBS)
    _act(client, CLUBS, "take_down_selected", [club], reason=REASON)

    club.refresh_from_db()
    assert club.taken_down_at is None


# Staff who may edit Clubs


def _roles_form() -> dict[str, str]:
    return {
        "roles-TOTAL_FORMS": "0",
        "roles-INITIAL_FORMS": "0",
        "roles-MIN_NUM_FORMS": "0",
        "roles-MAX_NUM_FORMS": "1000",
    }


def test_staff_name_a_new_club_and_only_moderate_an_existing_name(
    staff_client: Client,
) -> None:
    response = staff_client.post(
        reverse("admin:clubs_club_add"), {"name": OLD_NAME, **_roles_form()}
    )
    assert response.status_code == 302
    club = Club.objects.get(name=OLD_NAME)

    response = staff_client.post(
        reverse("admin:clubs_club_change", args=[club.pk]),
        {"name": NEW_NAME, "city": "Made-up City", "region": "", **_roles_form()},
    )

    assert response.status_code == 302
    club.refresh_from_db()
    assert (club.name, club.city) == (OLD_NAME, "Made-up City")


def test_a_form_save_never_writes_a_stale_name_back(
    staff_client: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A moderator's rename that commits after the form loaded the Club."""
    clean = Club.full_clean

    def rename_first(self: Club, *args: Any, **kwargs: Any) -> None:
        clean(self, *args, **kwargs)
        Club.objects.filter(pk=self.pk).update(name=NEW_NAME, name_locked=True)

    monkeypatch.setattr(Club, "full_clean", rename_first)

    response = staff_client.post(
        reverse("admin:clubs_club_change", args=[club.pk]),
        {"city": "Made-up City", "region": club.region, **_roles_form()},
    )

    assert response.status_code == 302
    club.refresh_from_db()
    assert (club.name, club.name_locked, club.city) == (NEW_NAME, True, "Made-up City")


# Closing reports


def test_a_moderator_closes_reports(client: Client, club: Club) -> None:
    reports = ClubReportFactory.create_batch(2, club=club)

    messages = _act(client, REPORTS, "close_selected", reports, reason=REASON)

    assert messages == ["2 report(s) closed."]
    assert not ClubReport.objects.filter(closed_at__isnull=True).exists()
    events = AuditEvent.objects.all()
    assert [event.action for event in events] == [AuditAction.CLUB_REPORT_CLOSE] * 2
    assert _act(client, REPORTS, "close_selected", reports, reason=REASON) == []


@pytest.mark.parametrize("page", [CLUBS, REPORTS])
def test_the_reason_box_asks_to_leave_the_name_out(
    client: Client, club: Club, page: str
) -> None:
    ClubReportFactory.create(club=club)

    assert "Reason (without the club&#x27;s name):" in _page(client, page)


def test_closing_needs_a_reason(client: Client, club: Club) -> None:
    report = ClubReportFactory.create(club=club)

    assert _act(client, REPORTS, "close_selected", [report], reason=" ") == [
        "Give a reason to close reports."
    ]
    report.refresh_from_db()
    assert report.is_open


def test_the_report_page_names_the_reporter_by_player_code_only(
    client: Client, club: Club
) -> None:
    player = PlayerFactory.create()
    report = ClubReportFactory.create(club=club, reporter=player.account)

    page = _page(client, "admin:clubs_clubreport_change", report.pk)
    listing = _page(client, REPORTS)

    assert player.public_code in page
    assert club.public_code in page
    assert reverse("admin:clubs_club_change", args=[club.pk]) in page
    for text in (page, listing):
        assert player.account.email not in text
        assert player.display_name not in text
        assert OLD_NAME not in text


def test_reports_are_read_only(client: Client, club: Club) -> None:
    report = ClubReportFactory.create(club=club)
    change = reverse("admin:clubs_clubreport_change", args=[report.pk])

    assert client.post(change, {"reason": "duplicate"}).status_code == 403
    _page(client, "admin:clubs_clubreport_add", status=403)
    _page(client, "admin:clubs_clubreport_delete", report.pk, status=403)
    assert "delete_selected" not in _page(client, REPORTS)


def test_no_lookup_on_the_reporter(client: Client, club: Club) -> None:
    report = ClubReportFactory.create(club=club)

    for lookup in ("reporter", "reporter__id__exact", "reporter__email"):
        response = client.get(reverse(REPORTS), {lookup: str(report.reporter_id)})
        assert response.status_code == 400


def test_the_list_filters_open_reports(client: Client, club: Club) -> None:
    ClubReportFactory.create(club=club, closed_at=timezone.now())
    still_open = ClubReportFactory.create(club=club)

    response = client.get(reverse(REPORTS), {"open": "yes"})

    assert [row.pk for row in response.context["cl"].result_list] == [still_open.pk]


def test_staff_who_may_only_view_reports_see_no_reporter(club: Club) -> None:
    player = PlayerFactory.create()
    report = ClubReportFactory.create(club=club, reporter=player.account)
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(Permission.objects.get(codename="view_clubreport"))
    client = _client(staff)

    page = _page(client, "admin:clubs_clubreport_change", report.pk)

    assert player.public_code not in page
    # Nor a link to a Club page they may not open.
    assert reverse("admin:clubs_club_change", args=[club.pk]) not in page


# A moderator who is an admin of the Club


@pytest.mark.parametrize("superuser", [False, True])
def test_an_admin_of_the_club_sees_no_report_on_it(club: Club, superuser: bool) -> None:
    report = ClubReportFactory.create(club=club)
    elsewhere = ClubReportFactory.create()
    client = _club_admin_client(club, superuser=superuser)

    listed = client.get(reverse(REPORTS)).context["cl"].result_list

    assert [row.pk for row in listed] == [elsewhere.pk]
    # Django sends an unknown row back to the index.
    response = client.get(reverse("admin:clubs_clubreport_change", args=[report.pk]))
    assert response.status_code == 302
    _act(client, REPORTS, "close_selected", [report], reason=REASON)
    report.refresh_from_db()
    assert report.is_open


def _delete_page(client: Client, club: Club) -> tuple[int, str]:
    response = client.get(reverse("admin:clubs_club_delete", args=[club.pk]))
    return response.status_code, response.content.decode()


def _delete_selected(client: Client, club: Club) -> tuple[int, str]:
    # With another Club, so the selection's page has something to list.
    other = Club.objects.exclude(pk=club.pk).first() or ClubFactory.create()
    response = client.post(
        reverse(CLUBS),
        {
            "action": "delete_selected",
            "_selected_action": [str(club.pk), str(other.pk)],
        },
    )
    return response.status_code, response.content.decode()


def _club_page(client: Client, club: Club) -> tuple[int, str]:
    response = client.get(reverse("admin:clubs_club_change", args=[club.pk]))
    return response.status_code, response.content.decode()


def _without_tokens(answer: tuple[int, str]) -> tuple[int, list[str]]:
    status, page = answer
    return status, [
        line
        for line in page.splitlines()
        if "csrfmiddlewaretoken" not in line and "nonce" not in line
    ]


@pytest.mark.parametrize("read", [_delete_page, _delete_selected, _club_page])
def test_no_page_tells_an_admin_of_the_club_that_a_report_exists(
    club: Club, read: Callable[[Client, Club], tuple[int, str]]
) -> None:
    client = _club_admin_client(club, superuser=True)
    before = _without_tokens(read(client, club))

    ClubReportFactory.create(club=club)

    assert _without_tokens(read(client, club)) == before
    assert Club.objects.filter(pk=club.pk).exists()


def test_other_staff_see_only_that_reports_block_a_delete(
    staff_client: Client, club: Club
) -> None:
    report = ClubReportFactory.create(club=club)

    for read in (_delete_page, _delete_selected):
        status, page = read(staff_client, club)
        assert status == 200
        assert "club report" in page
        assert f"Club report {report.pk}" not in page
        assert f"/admin/clubs/clubreport/{report.pk}/" not in page
