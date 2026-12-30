"""App reviews in the admin (#560, ADR 0128). Made-up data only.

The review admin is read-only, names each application by its client id,
and clears with a typed reason. The application's page and list show the
open review. Neither shows one to the application's owner or a member of
its owning Organizer. The Operations page counts the open ones.
"""

import re
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.admin_actions import REASON_TOO_LONG
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import direct_application
from apps.operations import registry
from apps.operations.services import take_samples
from apps.operations.tests.registering import restored_registry
from apps.partners.admin import (
    BLANK_CLEAR_REASON,
    NO_OPEN_REVIEW,
    REVIEW_NOT_SHOWN,
)
from apps.partners.models import ApplicationReview, PartnerApplication, ReviewCloseRule
from apps.partners.scopes import ScopeSet

pytestmark = pytest.mark.django_db

REVIEWS = "admin:partners_applicationreview_changelist"
REVIEW = "admin:partners_applicationreview_change"
APPLICATIONS = "admin:partners_partnerapplication_changelist"
APPLICATION = "admin:partners_partnerapplication_change"
NAME = "Made-up Person Name"
REASON = "Made-up clear reason."
OPENED = datetime(2026, 11, 3, 4, 25, tzinfo=UTC)


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _review(
    application: PartnerApplication | None = None, *, flag_count: int = 41
) -> ApplicationReview:
    review = ApplicationReview.objects.create(
        application=application or direct_application(name=NAME),
        flag_count=flag_count,
    )
    ApplicationReview.objects.filter(pk=review.pk).update(opened_at=OPENED)
    review.refresh_from_db()
    return review


def _owned_review(viewer: User, tie: str) -> ApplicationReview:
    """An open review ``viewer`` is tied to, as the application's owner or
    as a member of its owning Organizer."""
    if tie == "owner":
        return _review(direct_application(name=NAME, user=viewer))
    organizer = verified_organizer()
    OrganizerMemberFactory.create(organizer=organizer, account=viewer, role=tie)
    return _review(direct_application(name=NAME, organizer=organizer))


TIES = ["owner", *MemberRole.values]


def _get(client: Client, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def _review_url(review: ApplicationReview) -> str:
    return reverse(REVIEW, args=[review.pk])


def _column(page: str) -> list[str]:
    """The text of each row's open review column, in the list's order."""
    cells = re.findall(r'<td class="field-open_app_review">(.*?)</td>', page, re.DOTALL)
    return [re.sub(r"<[^>]+>", "", cell).strip() for cell in cells]


def _clear(
    client: Client, reviews: list[ApplicationReview], reason: str = REASON
) -> list[str]:
    response = client.post(
        reverse(REVIEWS),
        {
            "action": "clear_selected",
            "_selected_action": [str(review.pk) for review in reviews],
            "reason": reason,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


# The review admin


def test_a_moderator_sees_reviews_by_client_id_never_by_name() -> None:
    review = _review()
    client = _client(_moderator())
    application = review.application
    link = f'<a href="{reverse(APPLICATION, args=[application.pk])}">'

    for page in (_get(client, reverse(REVIEWS)), _get(client, _review_url(review))):
        assert f"{link}{application.client_id}</a>" in page
        assert NAME not in page
        assert "41" in page


def test_the_open_filter() -> None:
    opened = _review()
    closed = ApplicationReview.objects.create(
        application=direct_application(),
        flag_count=3,
        closed_at=timezone.now(),
        close_rule=ReviewCloseRule.MODERATOR,
    )
    client = _client(_moderator())
    url = reverse(REVIEWS)

    yes = _get(client, f"{url}?open=yes")
    no = _get(client, f"{url}?open=no")

    assert opened.application.client_id in yes
    assert closed.application.client_id not in yes
    assert opened.application.client_id not in no
    assert closed.application.client_id in no


def test_a_moderator_clears_one_with_a_typed_reason() -> None:
    review = _review()
    moderator = _moderator()

    assert _clear(_client(moderator), [review]) == ["1 app review(s) cleared."]

    review.refresh_from_db()
    assert review.close_rule == "moderator"
    [event] = AuditEvent.objects.filter(action=AuditAction.APPLICATION_REVIEW_CLOSE)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert not AuditEvent.objects.filter(action=AuditAction.ADMIN_ACTION).exists()


@pytest.mark.parametrize(
    ("reason", "message"),
    [("", BLANK_CLEAR_REASON), ("  ", BLANK_CLEAR_REASON), ("x" * 1001, None)],
)
def test_a_bad_reason_clears_nothing(reason: str, message: str | None) -> None:
    review = _review()

    messages = _clear(_client(_moderator()), [review], reason)

    assert messages == [message or REASON_TOO_LONG]
    review.refresh_from_db()
    assert review.is_open


def test_clearing_a_closed_one_again_says_nothing_was_cleared() -> None:
    review = _review()
    client = _client(_moderator())
    _clear(client, [review])

    assert _clear(client, [review]) == []

    assert (
        AuditEvent.objects.filter(action=AuditAction.APPLICATION_REVIEW_CLOSE).count()
        == 1
    )


def test_a_viewer_without_the_review_permission_cannot_clear() -> None:
    review = _review()
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_applicationreview"
        )
    )
    client = _client(staff)

    assert "clear_selected" not in _get(client, reverse(REVIEWS))
    _clear(client, [review])

    review.refresh_from_db()
    assert review.is_open


def test_staff_without_the_view_permission_cannot_open_it() -> None:
    _review()

    response = _client(UserFactory.create(is_staff=True)).get(reverse(REVIEWS))

    assert response.status_code == 403


def test_nobody_adds_changes_or_deletes_one() -> None:
    review = _review()
    client = _client(UserFactory.create(is_staff=True, is_superuser=True))
    delete = reverse("admin:partners_applicationreview_delete", args=[review.pk])

    assert client.get(reverse("admin:partners_applicationreview_add")).status_code == (
        403
    )
    assert client.get(delete).status_code == 403
    assert client.post(_review_url(review), {"flag_count": "1"}).status_code == 403


@pytest.mark.parametrize("tie", TIES)
def test_a_tied_moderator_does_not_see_or_clear_it(tie: str) -> None:
    moderator = _moderator()
    review = _owned_review(moderator, tie)
    other = _review()
    client = _client(moderator)

    listing = _get(client, reverse(REVIEWS))

    assert review.application.client_id not in listing
    assert other.application.client_id in listing
    assert client.get(_review_url(review)).status_code in (302, 404)
    _clear(client, [review])
    review.refresh_from_db()
    assert review.is_open


# The application's page and list


def test_the_page_and_the_list_link_the_open_review() -> None:
    review = _review()
    client = _client(_moderator())
    text = "Open since 2026-11-03 (UTC), flags counted: 41"

    page = _get(client, reverse(APPLICATION, args=[review.application_id]))
    listing = _get(client, reverse(APPLICATIONS))

    assert f'<a href="{_review_url(review)}">{text}</a>' in page
    assert f'<a href="{_review_url(review)}">{text}</a>' in listing


def test_a_closed_review_and_no_review_show_none() -> None:
    closed = _review()
    client = _client(_moderator())
    _clear(client, [closed])
    never = direct_application()

    for application in (closed.application, never):
        page = _get(client, reverse(APPLICATION, args=[application.pk]))
        assert NO_OPEN_REVIEW in page
        assert "Open since" not in page
    assert _column(_get(client, reverse(APPLICATIONS))) == [NO_OPEN_REVIEW] * 2


@pytest.mark.parametrize("tie", TIES)
def test_a_tied_moderator_reads_only_that_it_is_not_shown(tie: str) -> None:
    moderator = _moderator()
    review = _owned_review(moderator, tie)
    client = _client(moderator)
    url = reverse(APPLICATION, args=[review.application_id])

    page = _get(client, url)
    listing = _get(client, reverse(APPLICATIONS))
    ApplicationReview.objects.all().delete()

    assert REVIEW_NOT_SHOWN in page
    assert "Open since" not in page
    assert _review_url(review) not in page + listing
    assert _column(listing) == [REVIEW_NOT_SHOWN]
    # The same text when there is none, so it says nothing.
    assert REVIEW_NOT_SHOWN in _get(client, url)
    assert _column(_get(client, reverse(APPLICATIONS))) == [REVIEW_NOT_SHOWN]


def test_staff_who_may_not_view_reviews_read_that_it_is_not_shown() -> None:
    review = _review()
    staff: User = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_partnerapplication"
        )
    )
    client = _client(staff)

    page = _get(client, reverse(APPLICATION, args=[review.application_id]))

    assert REVIEW_NOT_SHOWN in page
    assert "Open since" not in page
    assert _column(_get(client, reverse(APPLICATIONS))) == [REVIEW_NOT_SHOWN]
    for choice in ("yes", "no"):
        assert _column(
            _get(client, f"{reverse(APPLICATIONS)}?app_review={choice}")
        ) == ([])


def test_the_lists_filter_leaves_hidden_ones_out_of_both_sides() -> None:
    moderator = _moderator()
    opened = _review()
    none = direct_application()
    hidden = _owned_review(moderator, "owner").application
    client = _client(moderator)
    url = reverse(APPLICATIONS)

    yes = _get(client, f"{url}?app_review=yes")
    no = _get(client, f"{url}?app_review=no")

    assert opened.application.client_id in yes
    assert none.client_id not in yes
    assert opened.application.client_id not in no
    assert none.client_id in no
    for page in (yes, no):
        assert hidden.client_id not in page


@pytest.mark.parametrize(
    "lookup",
    [
        "app_reviews__isnull=False",
        "app_reviews=1",
        "app_reviews__closed_at__isnull=1",
        "app_review_id__isnull=False",
        "app_review_flag_count__gte=1",
    ],
)
def test_no_list_lookup_tells_whether_there_is_a_review(lookup: str) -> None:
    moderator = _moderator()
    _owned_review(moderator, "owner")

    response = _client(moderator).get(f"{reverse(APPLICATIONS)}?{lookup}")

    assert response.status_code == 400


def test_the_add_page_shows_no_review() -> None:
    client = _client(UserFactory.create(is_staff=True, is_superuser=True))

    assert "Open since" not in _get(
        client, reverse("admin:partners_partnerapplication_add")
    )


def _queries(client: Client, url: str) -> int:
    with CaptureQueriesContext(connection) as captured:
        _get(client, url)
    return len(captured)


@pytest.mark.parametrize("name", [REVIEWS, APPLICATIONS])
def test_the_lists_make_no_query_per_row(name: str) -> None:
    client = _client(_moderator())
    _review()
    url = reverse(name)
    _get(client, url)
    one = _queries(client, url)

    for _ in range(4):
        _review()

    assert _queries(client, url) == one


# The application admin's own work still goes through


def test_an_application_action_works_with_an_open_review() -> None:
    application = direct_application(
        name=NAME, requested_scope_set=ScopeSet.SUBMITTER, user=UserFactory.create()
    )
    review = _review(application)
    client = _client(_moderator())

    client.post(
        reverse(APPLICATIONS),
        {
            "action": "withdraw_direct_selected",
            "_selected_action": [str(application.pk)],
            "reason": REASON,
        },
    )

    review.refresh_from_db()
    assert review.close_rule == "direct_approval_ended"
    application.refresh_from_db()
    assert application.direct_approved_at is None


def test_deleting_an_application_with_a_review_is_refused() -> None:
    review = _review()
    plain = direct_application()
    client = _client(UserFactory.create(is_staff=True, is_superuser=True))
    data = {
        "action": "delete_selected",
        "_selected_action": [str(review.application_id)],
        "post": "yes",
    }

    page = client.post(reverse(APPLICATIONS), data).content.decode()

    assert PartnerApplication.objects.filter(pk=review.application_id).exists()
    assert "application review" in page
    assert f"Application review {review.pk}" not in page

    data["_selected_action"] = [str(plain.pk)]
    client.post(reverse(APPLICATIONS), data)
    assert not PartnerApplication.objects.filter(pk=plain.pk).exists()


# The Operations page


def test_the_operations_page_counts_open_reviews() -> None:
    _review()
    _review()
    _clear(_client(_moderator()), [_review()])
    activity = reverse("admin:operations_tab", args=["activity"])
    staff: User = UserFactory.create(is_staff=True)
    with restored_registry():
        registry._collectors[:] = [
            one
            for one in registry.collectors()
            if one.metrics[0].name.startswith("app_reviews_")
        ]
        take_samples()
    # The count needs the permission of its list (ADR 0165).
    assert "App reviews" not in _get(_client(staff), activity)

    html = _get(_client(_moderator()), activity)

    found = re.search(
        r'<div class="module" id="ops-facts">(.*?)</div>', html, re.DOTALL
    )
    assert found
    section = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(1)))
    assert re.search(r"App reviews 2 waiting, .*days: 1, too few", section)
