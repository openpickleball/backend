"""The admin for Moderator Questions and Re-reviews (#394). Made-up data
only.

The verification request admin's "Ask the organizer for more information"
action uses the typed reason as the question; a blank one asks nothing,
and a refused request is warned by OPEN Code with fixed text. Its
moderator checklist shows the open question (escaped), or none, and how
many were answered. The re-review admin is read-only, leaves out the
viewer's own Organizers, and clears with a typed reason. The Organizer
page's "Moderator review" section shows the open re-review. The
Operations page counts open questions, overdue ones, and open
re-reviews.
"""

import re
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    MemberRole,
    Organizer,
    OrganizerRereview,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
    RereviewTrigger,
)
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
    verified_organizer,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.operations.tests.queue_records import sample_the_queues

pytestmark = pytest.mark.django_db

REQUESTS = "admin:clubs_organizerverificationrequest_changelist"
REREVIEWS = "admin:clubs_organizerrereview_changelist"
NAME = "Made-up Organizer Person"
NOTE = "Made-up <b>question</b> about the ladder?"
REASON = "Made-up clear reason."


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _messages(response: object) -> list[str]:
    return [str(m) for m in get_messages(response.wsgi_request)]  # type: ignore[attr-defined]


def _ask(client: Client, request: OrganizerVerificationRequest, note: str) -> list[str]:
    response = client.post(
        reverse(REQUESTS),
        {
            "action": "ask_selected",
            "_selected_action": [str(request.pk)],
            "reason": note,
        },
        follow=True,
    )
    assert response.status_code == 200
    return _messages(response)


def _request() -> OrganizerVerificationRequest:
    return verification_request(OrganizerFactory.create(name=NAME))


def _page(client: Client, request: OrganizerVerificationRequest) -> str:
    response = client.get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    )
    assert response.status_code == 200
    return response.content.decode()


# Asking


def test_a_moderator_asks_through_the_action() -> None:
    request = _request()

    messages = _ask(_client(_moderator()), request, NOTE)

    assert messages == ["1 question(s) asked."]
    assert request.questions.get().note == NOTE
    assert (
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION
        ).count()
        == 1
    )
    for message in messages:
        assert NAME not in message


def test_a_blank_question_asks_nothing() -> None:
    request = _request()

    messages = _ask(_client(_moderator()), request, "   ")

    assert messages == ["Write the question to ask in the reason box."]
    assert not OrganizerVerificationQuestion.objects.exists()


def test_a_second_ask_is_warned_by_code_and_asks_nothing() -> None:
    request = _request()
    client = _client(_moderator())
    _ask(client, request, NOTE)

    messages = _ask(client, request, "Made-up second question.")

    assert messages == [
        f"Request on {request.organizer.public_code} was not asked: "
        "The request already has an open question."
    ]
    assert request.questions.count() == 1


def test_the_checklist_shows_the_open_question_escaped() -> None:
    request = _request()
    client = _client(_moderator())

    before = _page(client, request)
    assert "No open question" in before

    _ask(client, request, NOTE)
    page = _page(client, request)

    assert "Open question asked" in page
    assert "Answer by" in page
    assert "Made-up &lt;b&gt;question&lt;/b&gt;" in page
    assert "<b>question</b>" not in page
    assert "Questions answered: 0" in page


# Re-reviews


def _rereview(organizer: Organizer | None = None) -> OrganizerRereview:
    return OrganizerRereview.objects.create(
        organizer=organizer or verified_organizer(name=NAME),
        trigger=RereviewTrigger.UNUSUAL_FLAGS,
        flag_count=3,
    )


def _clear(client: Client, rereview: OrganizerRereview, reason: str) -> list[str]:
    response = client.post(
        reverse(REREVIEWS),
        {
            "action": "clear_selected",
            "_selected_action": [str(rereview.pk)],
            "reason": reason,
        },
        follow=True,
    )
    assert response.status_code == 200
    return _messages(response)


def test_a_moderator_sees_and_clears_a_rereview() -> None:
    rereview = _rereview()
    client = _client(_moderator())

    listing = client.get(reverse(REREVIEWS)).content.decode()
    assert rereview.organizer.public_code in listing
    assert NAME not in listing

    messages = _clear(client, rereview, REASON)

    assert messages == ["1 re-review(s) cleared."]
    rereview.refresh_from_db()
    assert rereview.close_rule == "moderator"
    [event] = AuditEvent.objects.filter(action=AuditAction.ORGANIZER_REREVIEW_CLOSE)
    assert event.reason == REASON


def test_clearing_without_a_reason_changes_nothing() -> None:
    rereview = _rereview()

    messages = _clear(_client(_moderator()), rereview, "")

    assert messages == ["Give a reason to clear re-reviews."]
    rereview.refresh_from_db()
    assert rereview.is_open


def test_a_member_moderator_does_not_see_their_organizers_rereview() -> None:
    rereview = _rereview()
    moderator = _moderator()
    OrganizerMemberFactory.create(
        organizer=rereview.organizer, account=moderator, role=MemberRole.ADMIN
    )
    client = _client(moderator)

    listing = client.get(reverse(REREVIEWS)).content.decode()
    page = client.get(
        reverse("admin:clubs_organizerrereview_change", args=[rereview.pk])
    )

    assert rereview.organizer.public_code not in listing
    assert page.status_code in (302, 404)
    _clear(client, rereview, REASON)
    rereview.refresh_from_db()
    assert rereview.is_open


def test_the_rereview_admin_cannot_add_change_or_delete() -> None:
    rereview = _rereview()
    client = _client(UserFactory.create(is_staff=True, is_superuser=True))

    assert client.get(reverse("admin:clubs_organizerrereview_add")).status_code == 403
    assert (
        client.get(
            reverse("admin:clubs_organizerrereview_delete", args=[rereview.pk])
        ).status_code
        == 403
    )


def test_staff_without_the_view_permission_cannot_open_it() -> None:
    _rereview()
    client = _client(UserFactory.create(is_staff=True))

    assert client.get(reverse(REREVIEWS)).status_code == 403


def test_the_organizer_page_shows_the_open_rereview() -> None:
    organizer = verified_organizer(name=NAME)
    client = _client(_moderator())
    url = reverse("admin:clubs_organizer_change", args=[organizer.pk])

    assert "Open re-review: none" in client.get(url).content.decode()

    _rereview(organizer)
    page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", client.get(url).content.decode()))

    assert "Open re-review: Unusual submission flags passed the threshold" in page
    assert "flags counted: 3" in page


def test_the_organizer_page_hides_the_rereview_from_a_viewer_without_review() -> None:
    organizer = verified_organizer()
    _rereview(organizer)
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="view_organizer"
        )
    )

    page = _client(staff).get(
        reverse("admin:clubs_organizer_change", args=[organizer.pk])
    )

    assert "re-review" not in page.content.decode()


# Operations page


def _review_queues(html: str) -> str:
    match = re.search(
        r'<div class="module" id="ops-facts">(.*?)</div>', html, re.DOTALL
    )
    assert match
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group(1)))


def test_the_operations_page_counts_questions_and_rereviews() -> None:
    moderator = _moderator()
    fresh = _request()
    overdue = _request()
    ask_question(fresh, actor=moderator, note="Made-up question.")
    old = ask_question(overdue, actor=moderator, note="Made-up question.")
    OrganizerVerificationQuestion.objects.filter(pk=old.pk).update(
        asked_at=timezone.now() - timedelta(days=30)
    )
    _rereview()
    activity = reverse("admin:operations_tab", args=["activity"])
    staff: User = UserFactory.create(is_staff=True)
    sample_the_queues()
    # The counts need the permission of the list they are in (ADR 0165).
    shown = _client(staff).get(activity).content.decode()
    assert "Moderator Questions" not in shown
    assert "Re-reviews" not in shown

    html = _client(moderator).get(activity).content.decode()
    section = _review_queues(html)

    assert "Verification requests 2 waiting" in section
    assert "Moderator Questions 2 waiting" in section
    assert "Overdue Moderator Questions 1 " in section
    assert "Re-reviews 1 waiting" in section
