"""Staff see that an Organizer is closed and cannot change it (#889).

Its page is view-only, so it cannot be renamed or given a member there,
the verify action refuses it by its OPEN Code, and a change posted from a
form loaded before the close is refused. No grant, Event, or Partner
Application form accepts it. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.forms.models import BaseModelForm
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.models import (
    CLOSED_ORGANIZER_MESSAGE,
    REMOVED_ORGANIZER_NAME,
    ClubOrganizerGrant,
    MemberRole,
    Organizer,
    OrganizerMember,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    closed_organizer,
    verify_login_address,
)
from apps.events.models import Event
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:clubs_organizer_changelist"


@pytest.fixture
def staff() -> Client:
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True, mfa=True))
    return client


def _change_url(organizer: Organizer) -> str:
    return reverse("admin:clubs_organizer_change", args=[organizer.pk])


def _form(name: str, account_pk: int | None = None) -> dict[str, Any]:
    """The change form, with one new admin member when ``account_pk`` is
    given."""
    data: dict[str, Any] = {
        "name": name,
        "members-TOTAL_FORMS": 0 if account_pk is None else 1,
        "members-INITIAL_FORMS": 0,
    }
    if account_pk is not None:
        data |= {"members-0-account": account_pk, "members-0-role": MemberRole.ADMIN}
    return data


def test_the_list_shows_which_organizers_are_closed(staff: Client) -> None:
    OrganizerFactory.create()
    closed_organizer()

    page = staff.get(reverse(CHANGELIST))

    assert page.status_code == 200
    assert "Closed" in page.content.decode()
    changelist = page.context["cl"]
    column = changelist.model_admin.is_closed
    assert sorted(column(row) for row in changelist.result_list) == [False, True]


def test_the_page_of_a_closed_organizer_is_view_only(staff: Client) -> None:
    organizer = closed_organizer()

    page = staff.get(_change_url(organizer))

    assert page.status_code == 200
    assert page.context["has_change_permission"] is False
    assert not page.context["adminform"].form.fields
    [members] = page.context["inline_admin_formsets"]
    assert members.has_add_permission is False
    assert "Closed at:" in page.content.decode()


def test_an_open_organizer_is_still_renamed_and_given_a_member(staff: Client) -> None:
    organizer = OrganizerFactory.create()
    account = verify_login_address(UserFactory.create())

    response = staff.post(_change_url(organizer), _form("Made-up New Name", account.pk))

    assert response.status_code == 302
    organizer.refresh_from_db()
    assert organizer.name == "Made-up New Name"
    assert organizer.members.get().account_id == account.pk


def test_a_closed_organizer_is_not_renamed_or_given_a_member(staff: Client) -> None:
    organizer = closed_organizer()
    account = verify_login_address(UserFactory.create())
    events = AuditEvent.objects.count()

    response = staff.post(_change_url(organizer), _form("Made-up New Name", account.pk))

    assert response.status_code == 403
    organizer.refresh_from_db()
    assert organizer.name == REMOVED_ORGANIZER_NAME
    assert not OrganizerMember.objects.exists()
    assert AuditEvent.objects.count() == events


def test_a_change_validated_before_the_close_is_refused(
    staff: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    organizer = OrganizerFactory.create()
    events = AuditEvent.objects.count()
    post_clean = BaseModelForm._post_clean  # type: ignore[attr-defined]

    def validate_then_close(form: Any) -> None:
        post_clean(form)
        if isinstance(form.instance, Organizer):
            Organizer.objects.filter(pk=organizer.pk).update(closed_at=timezone.now())

    monkeypatch.setattr(BaseModelForm, "_post_clean", validate_then_close)

    response = staff.post(_change_url(organizer), _form("Made-up New Name"))

    assert response.status_code == 403
    organizer.refresh_from_db()
    assert organizer.name != "Made-up New Name"
    assert AuditEvent.objects.count() == events


def test_the_verify_action_refuses_a_closed_organizer(staff: Client) -> None:
    organizer = closed_organizer()

    response = staff.post(
        reverse(CHANGELIST),
        {
            "action": "verify_selected",
            "_selected_action": [str(organizer.pk)],
            "reason": "Made-up verification reason.",
            "evidence_level": "basic",
        },
        follow=True,
    )

    [message] = [str(m) for m in get_messages(response.wsgi_request)]
    assert message == (
        f"{organizer.public_code} was not verified: {CLOSED_ORGANIZER_MESSAGE}"
    )
    organizer.refresh_from_db()
    assert not organizer.is_verified


def test_no_form_that_names_an_organizer_accepts_a_closed_one(staff: Client) -> None:
    organizer = closed_organizer()
    today = timezone.now().date().isoformat()
    forms: dict[str, dict[str, Any]] = {
        "admin:clubs_cluborganizergrant_add": {"club": ClubFactory.create().pk},
        "admin:partners_organizerapplicationgrant_add": {
            "application": PartnerApplicationFactory.create().pk
        },
        "admin:events_event_add": {
            "name": "Made-up Cup",
            "kind": "league",
            "start_date": today,
            "end_date": today,
        },
    }

    for url, data in forms.items():
        page = staff.post(reverse(url), {**data, "organizer": organizer.pk})
        assert page.status_code == 200, url
        assert page.context["adminform"].form.errors == {
            "organizer": [CLOSED_ORGANIZER_MESSAGE]
        }, url

    for model in (ClubOrganizerGrant, OrganizerApplicationGrant, Event):
        assert not model._default_manager.exists()
