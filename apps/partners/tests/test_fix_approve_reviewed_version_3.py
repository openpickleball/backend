"""Review findings on the review version (issue #631), round 2.

The change page keeps in the session the version of the application it
was rendered from, not of a row read again afterwards: a save that lands
between the page's load and that read would otherwise be held as seen.
Made-up data only.
"""

from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners import approval
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.models import NOT_IN_FULL_SAVE, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."
NAME = "Made-up Zqxj Third Round App"
RENAMED = "Made-up Zqxj Third Round Renamed"
CHANGED_SINCE_REVIEW = (
    "The application changed after your page loaded. Reload the page and "
    "review it again."
)


def _moderator_client() -> Client:
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(account)
    return client


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _state(application: PartnerApplication) -> dict[str, Any]:
    stored = _stored(application)
    return {name: getattr(stored, name) for name in NOT_IN_FULL_SAVE}


class _FormInputs(HTMLParser):
    """The hidden inputs inside ``<form id="changelist-form">``."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.inside: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            if self.depth or values.get("id") == "changelist-form":
                self.depth += 1
            return
        if tag == "input" and values.get("type") == "hidden" and self.depth:
            self.inside[values.get("name", "")] = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self.depth:
            self.depth -= 1


def _list_version(client: Client, application: PartnerApplication) -> dict[str, str]:
    response = client.get(reverse(CHANGELIST))
    assert response.status_code == 200
    parser = _FormInputs()
    parser.feed(response.content.decode())
    name = f"review_version_{application.pk}"
    return {name: parser.inside[name]}


def _approve_direct(
    client: Client, application: PartnerApplication, versions: dict[str, str]
) -> list[str]:
    response = client.post(
        reverse(CHANGELIST),
        {
            "action": "approve_direct_selected",
            "_selected_action": [str(application.pk)],
            "reason": REASON,
            **versions,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _approved() -> PartnerApplication:
    application = reviewable_application(organizer=verified_organizer(), name=NAME)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, ScopeSet.SUBMITTER)


def _rename_after_load(
    monkeypatch: pytest.MonkeyPatch, application: PartnerApplication
) -> None:
    """The first GET of the change page loads the row, then a rename is
    saved before the page renders, as a save committing in between."""
    original = PartnerApplicationAdmin.get_object
    done: list[bool] = []

    def get_object(
        self: PartnerApplicationAdmin,
        request: Any,
        object_id: str,
        from_field: str | None = None,
    ) -> PartnerApplication | None:
        loaded = original(self, request, object_id, from_field)
        if request.method == "GET" and not done:
            done.append(True)
            other = _stored(application)
            other.name = RENAMED
            other.save()
        return loaded

    monkeypatch.setattr(PartnerApplicationAdmin, "get_object", get_object)


def test_the_page_shows_and_keeps_the_version_it_was_rendered_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = _approved()
    shown = approval.review_version(_stored(application))
    client = _moderator_client()
    _rename_after_load(monkeypatch, application)

    page = client.get(reverse(CHANGE, args=[application.pk]))

    assert page.status_code == 200
    assert shown[:8] in page.content.decode()
    assert approval.review_version(_stored(application)) != shown


def test_a_save_between_the_load_and_the_render_is_not_held_as_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = _approved()
    client = _moderator_client()
    _rename_after_load(monkeypatch, application)
    assert client.get(reverse(CHANGE, args=[application.pk])).status_code == 200
    versions = _list_version(client, application)
    state = _state(application)

    messages = _approve_direct(client, application, versions)

    assert messages == [
        f"{application.client_id} was not changed: {CHANGED_SINCE_REVIEW}"
    ]
    assert _state(application) == state
    assert not AuditEvent.objects.filter(
        action=AuditAction.OAUTH_APP_DIRECT_APPROVE
    ).exists()
