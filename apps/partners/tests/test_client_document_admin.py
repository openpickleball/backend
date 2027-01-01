"""Reading a client ID metadata document in the admin (issue #943, ADR
0159).

One action, for an Account that may review applications, with a typed
reason and one application selected. No transaction is open while the
document is read. An application that has one keeps its client id and
return addresses out of every form. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners import approval
from apps.partners.admin import (
    BLANK_REVIEW_REASON,
    DOCUMENT_CLIENT_ID_MESSAGE,
    DOCUMENT_ONE_APPLICATION,
    DOCUMENT_UNCHANGED,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    change_url,
    commit_before_save,
    form_data,
    staff_client,
    stored_row,
)
from apps.partners.tests.client_document_host import (
    ADDRESS,
    RETURN_ADDRESS,
    FakeDocumentHost,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    assistant_application,
    reviewable_application,
)

CHANGELIST = "admin:partners_partnerapplication_changelist"
READ = "read_client_document_selected"
REASON = "Made-up review reason."


def _moderator_client() -> Client:
    account = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(account)
    return client


def _assistant(**kwargs: Any) -> PartnerApplication:
    return assistant_application(
        approved=False, organizer=verified_organizer(), **kwargs
    )


def _from_document() -> PartnerApplication:
    return _assistant(client_id=ADDRESS, redirect_uris=RETURN_ADDRESS)


def _run(
    *applications: PartnerApplication,
    client: Client | None = None,
    reason: str = REASON,
    address: str = ADDRESS,
) -> list[str]:
    response = (client or _moderator_client()).post(
        reverse(CHANGELIST),
        {
            "action": READ,
            "_selected_action": [str(app.pk) for app in applications],
            "reason": reason,
            "client_document": address,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


@pytest.mark.django_db
def test_a_moderator_reads_a_document(client_document_host: FakeDocumentHost) -> None:
    application = _assistant()
    client_document_host.publish()

    assert _run(application) == [
        "1 application(s) updated from their client ID metadata document."
    ]

    row = stored_row(application)
    assert (row["client_id"], row["redirect_uris"]) == (ADDRESS, RETURN_ADDRESS)
    # The service's event, and no second one from the admin.
    assert AuditEvent.objects.filter(
        action=AuditAction.OAUTH_APP_CLIENT_DOCUMENT
    ).exists()
    assert not AuditEvent.objects.filter(action=AuditAction.ADMIN_ACTION).exists()
    assert _run(application, address="") == [DOCUMENT_UNCHANGED]


@pytest.mark.django_db
def test_a_refusal_warns_with_fixed_text(
    client_document_host: FakeDocumentHost,
) -> None:
    application = reviewable_application(organizer=verified_organizer())

    assert _run(application) == [
        f"{application.client_id} was not changed: {approval.DOCUMENT_NOT_ASSISTANT}"
    ]
    assert client_document_host.asked == []


@pytest.mark.django_db
def test_it_needs_a_reason(client_document_host: FakeDocumentHost) -> None:
    assert _run(_assistant(), reason=" ") == [BLANK_REVIEW_REASON]
    assert client_document_host.asked == []


@pytest.mark.django_db
@pytest.mark.parametrize("address", [ADDRESS, ""])
def test_it_reads_one_application_at_a_time(
    client_document_host: FakeDocumentHost, address: str
) -> None:
    assert _run(_assistant(), _from_document(), address=address) == [
        DOCUMENT_ONE_APPLICATION
    ]
    assert client_document_host.asked == []


@pytest.mark.django_db
def test_staff_who_cannot_review_cannot_read_one(
    client_document_host: FakeDocumentHost,
) -> None:
    account = UserFactory.create(is_staff=True, mfa=True)
    account.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="partners",
            codename__in=["view_partnerapplication", "change_partnerapplication"],
        )
    )
    client = Client()
    client.force_login(account)

    _run(_assistant(), client=client)

    assert client_document_host.asked == []


@pytest.mark.django_db(transaction=True)
def test_no_transaction_is_open_while_it_is_read(
    client_document_host: FakeDocumentHost,
) -> None:
    """It is refused, so nothing is recorded: the audit table refuses this
    test's flush once it has a row."""
    client_document_host.publish(status=404)
    # A transactional test starts with no group: grant the permission.
    account = UserFactory.create(is_staff=True, is_superuser=True, mfa=True)
    client = Client()
    client.force_login(account)

    _run(assistant_application(approved=False), client=client)

    assert client_document_host.in_transaction == [False]


# The forms.


@pytest.mark.django_db
def test_its_client_id_and_return_addresses_are_read_only() -> None:
    client = staff_client()

    with_one = client.get(change_url(_from_document())).context["adminform"].form
    without = client.get(change_url(_assistant())).context["adminform"].form

    assert not {"client_id", "redirect_uris"} & set(with_one.fields)
    assert {"client_id", "redirect_uris"} <= set(without.fields)


@pytest.mark.django_db
def test_a_form_from_before_the_document_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = _assistant()
    client = staff_client()
    data = form_data(client, application)

    def read() -> None:
        PartnerApplication.objects.filter(pk=application.pk).update(
            client_id=ADDRESS, redirect_uris=RETURN_ADDRESS
        )

    commit_before_save(monkeypatch, application, read)
    before = stored_row(application)

    response = client.post(change_url(application), {**data, "name": "Made-up Other"})

    assert response.status_code == 403
    assert stored_row(application) == before


@pytest.mark.django_db
@pytest.mark.parametrize("typed", [ADDRESS, "HTTPS://assistant.example.com/a"])
def test_staff_cannot_type_an_address_as_a_client_id(typed: str) -> None:
    client = staff_client()
    application = _assistant()
    data = {**form_data(client, application), "client_id": typed}

    changed = client.post(change_url(application), data)
    added = client.post(reverse("admin:partners_partnerapplication_add"), data)

    for response in (changed, added):
        assert response.status_code == 200
        errors = response.context["adminform"].form.errors
        assert errors["client_id"] == [DOCUMENT_CLIENT_ID_MESSAGE]
    assert stored_row(application)["redirect_uris"] == LINKING_REDIRECT_URI
    assert PartnerApplication.objects.count() == 1


@pytest.mark.django_db
def test_an_ordinary_client_id_is_still_typed() -> None:
    client = staff_client()
    application = _assistant()
    data = {**form_data(client, application), "client_id": "made-up-client-id"}

    assert client.post(change_url(application), data).status_code == 302

    assert stored_row(application)["client_id"] == "made-up-client-id"
