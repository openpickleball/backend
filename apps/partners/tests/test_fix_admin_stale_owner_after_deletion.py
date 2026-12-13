"""A staff save never brings back what an owner's deletion cleared (#615).

Two ways past the check of the stored row: a change page opened before
the deletion and posted after it, whose POST reads the cleared row, and a
save that gives the application to an Account that was deleted, while the
stored owner is someone else. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit
from apps.partners.approval import withdraw_direct
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    REASON,
    PausedRecorder,
    approve_for_direct,
    approved_platform,
    change_url,
    commit_before_save,
    form_data,
    in_thread,
    staff_client,
    stored_row,
    waits_on_a_lock,
)
from apps.partners.tests.factories import PartnerApplicationFactory, reviewer

CONTACT = "security@example.org"
PURPOSE = "Made-up purpose."


def _application(owner: User, **kwargs: Any) -> PartnerApplication:
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=owner, **kwargs
    )
    return application


@pytest.mark.django_db
@pytest.mark.parametrize("registered", [True, False])
def test_a_page_opened_before_the_deletion_brings_nothing_back(
    registered: bool,
) -> None:
    owner: User = UserFactory.create()
    given = {"purpose": PURPOSE, "security_contact_email": CONTACT}
    application = _application(owner, **(given if registered else {}))
    client = staff_client()
    page = {**form_data(client, application), **given}
    assert page["name"]
    delete_account(owner, actor=owner)

    response = client.post(change_url(application), page)

    assert response.status_code == 302
    row = stored_row(application)
    assert row["name"] == ""
    assert row["purpose"] == ""
    assert row["security_contact_email"] == ""


def _delete(owner: User) -> None:
    assert delete_account(owner, actor=owner).account_kept


def _deactivate(owner: User) -> None:
    User.objects.filter(pk=owner.pk).update(is_active=False)


@pytest.mark.django_db
@pytest.mark.parametrize("end_owner", [_delete, _deactivate])
def test_a_kept_name_can_be_corrected_after_the_direct_approval_is_withdrawn(
    end_owner: Callable[[User], None],
) -> None:
    """A deletion keeps the name of an application that was ever approved,
    and a deactivation clears nothing. Players still see that name, so
    staff can correct it once a moderator withdrew the approval."""
    owner: User = UserFactory.create(mfa=True)
    application = approved_platform(user=owner)
    approve_for_direct(application)
    approve_for_direct(application)
    end_owner(owner)
    assert stored_row(application)["name"] == application.name
    withdraw_direct(application, actor=reviewer(), reason=REASON)
    client = staff_client()

    response = client.post(
        change_url(application),
        {**form_data(client, application), "name": "Made-up Other App"},
    )

    assert response.status_code == 302
    assert stored_row(application)["name"] == "Made-up Other App"


@pytest.mark.django_db
def test_a_deleted_owners_kept_name_is_locked_only_by_a_direct_approval() -> None:
    owner: User = UserFactory.create(mfa=True)
    application = approved_platform(user=owner)
    _delete(owner)
    client = staff_client()
    page = form_data(client, application)

    client.post(change_url(application), {**page, "name": "Made-up Other App"})
    assert stored_row(application)["name"] == "Made-up Other App"

    # A raw write: the service refuses an application whose owner is gone.
    PartnerApplication.objects.filter(pk=application.pk).update(
        direct_first_approved_at=timezone.now(), direct_first_approved_by=reviewer()
    )
    client.post(change_url(application), {**page, "name": "Made-up Third App"})
    assert stored_row(application)["name"] == "Made-up Other App"


@pytest.mark.django_db
def test_an_old_form_does_not_give_the_application_back_to_a_deleted_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner was deleted, and another save then named a new owner."""
    owner: User = UserFactory.create()
    application = _application(owner, purpose=PURPOSE, security_contact_email=CONTACT)
    client = staff_client()
    data = form_data(client, application)

    def delete_then_move() -> None:
        delete_account(owner, actor=owner)
        PartnerApplication.objects.filter(pk=application.pk).update(
            user=UserFactory.create()
        )

    commit_before_save(monkeypatch, application, delete_then_move)
    before = stored_row(application)

    response = client.post(change_url(application), data)

    assert stored_row(application) == before
    assert response.status_code == 403


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kept", [True, False])
def test_a_save_naming_an_owner_whose_deletion_is_in_flight_is_refused(
    monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    """Real locks: the save waits for the new owner's deletion, then finds
    the Account cleared, or gone when nothing kept it."""
    application = _application(UserFactory.create())
    new_owner: User = UserFactory.create()
    if kept:
        _application(new_owner)
    client = staff_client()
    data = {
        **form_data(client, application),
        "user": new_owner.pk,
        "purpose": PURPOSE,
    }
    before = stored_row(application)
    recorder = PausedRecorder()
    monkeypatch.setattr(deletion, "record_event", recorder)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    deleted: list[object] = []
    saved: list[object] = []

    deleting = in_thread(
        lambda: delete_account(new_owner, actor=new_owner).account_kept, deleted
    )
    assert recorder.reached.wait(timeout=20)
    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    waited = waits_on_a_lock()
    recorder.release.set()
    deleting.join(timeout=30)
    saving.join(timeout=30)

    assert waited
    assert deleted == [kept]
    assert saved == [403]
    assert stored_row(application) == before
