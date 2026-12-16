"""The admin's add form never creates an application owned by a deleted
Account (#633).

A deletion clears the Account it keeps; an application added for it
would hold registration data that no deletion clears. An Account that
staff only deactivated is still accepted, as on the change form. Made-up
data only.
"""

from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit, services
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    PausedRecorder,
    in_thread,
    staff_client,
    waits_on_a_lock,
)
from apps.partners.tests.factories import PartnerApplicationFactory

ADD = "admin:partners_partnerapplication_add"
DELETED_OWNER = "This Account was deleted. Choose another owner."
PURPOSE = "Made-up purpose."


def _add_data(client: Client, owner: User) -> dict[str, Any]:
    """What the add page would post, naming ``owner``."""
    page = client.get(reverse(ADD))
    assert page.status_code == 200
    form = page.context["adminform"].form
    return {
        **{
            name: form[name].value()
            for name in form.fields
            if form[name].value() is not None
        },
        "name": "Made-up Added App",
        "client_type": PartnerApplication.CLIENT_CONFIDENTIAL,
        "authorization_grant_type": PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        "user": owner.pk,
        "purpose": PURPOSE,
    }


def _kept_owner() -> User:
    """An Account that a deletion keeps: it owns an application."""
    owner: User = UserFactory.create()
    PartnerApplicationFactory.create(user=owner)
    return owner


@pytest.mark.django_db
def test_a_deleted_owner_is_refused_on_the_add_form() -> None:
    owner = _kept_owner()
    assert delete_account(owner, actor=owner).account_kept
    client = staff_client()
    data = _add_data(client, owner)
    count = PartnerApplication.objects.count()

    response = client.post(reverse(ADD), data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors["user"] == [DELETED_OWNER]
    assert PartnerApplication.objects.count() == count


@pytest.mark.django_db
def test_a_deactivated_owner_is_accepted_on_the_add_form() -> None:
    owner: User = UserFactory.create()
    User.objects.filter(pk=owner.pk).update(is_active=False)
    client = staff_client()

    response = client.post(reverse(ADD), _add_data(client, owner))

    assert response.status_code == 302
    added = PartnerApplication.objects.get(name="Made-up Added App")
    assert added.user_id == owner.pk


@pytest.mark.django_db(transaction=True)
def test_an_add_naming_an_owner_whose_deletion_is_in_flight_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real locks: the form checks the owner before the deletion commits,
    so the save waits for the deletion and then finds the Account
    cleared."""
    owner = _kept_owner()
    client = staff_client()
    data = _add_data(client, owner)
    count = PartnerApplication.objects.count()
    # The deletion's only event comes after it cleared the application
    # contacts and before it clears the Account: it holds the Account row.
    recorder = PausedRecorder()
    monkeypatch.setattr(deletion, "record_event", recorder)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    deleted: list[object] = []
    saved: list[object] = []

    deleting = in_thread(
        lambda: delete_account(owner, actor=owner).account_kept, deleted
    )
    assert recorder.reached.wait(timeout=20)
    saving = in_thread(lambda: client.post(reverse(ADD), data).status_code, saved)
    waited = waits_on_a_lock()
    recorder.release.set()
    deleting.join(timeout=30)
    saving.join(timeout=30)

    assert waited
    assert deleted == [True]
    assert saved == [403]
    assert PartnerApplication.objects.count() == count
