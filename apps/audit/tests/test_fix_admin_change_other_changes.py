"""An admin save's ``admin.change`` lists only what the save changed (#630).

The admin read the stored row when it loaded the object for the POST, and
compared it with the row after the save. A change another person
committed in between, to a field the save does not write back (a
Partner Application's review and request fields, or a many-to-many field
the form leaves alone), was listed as the staff member's own. The before
state is now read under the row lock as the save writes the row.
Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from apps.accounts.admin import GroupAdmin
from apps.accounts.forms import AdminPasswordChangeForm
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit
from apps.audit.models import AuditAction, AuditEvent
from apps.partners import approval
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    approve_for_linking,
    approved_platform,
    change_url,
    form_data,
    in_thread,
    staff_client,
    waits_on_a_lock,
)
from apps.partners.tests.factories import PartnerApplicationFactory

NEW_NAME = "Made-up Other App"


def _before_the_save(
    monkeypatch: pytest.MonkeyPatch,
    owner: type,
    name: str,
    meanwhile: Callable[[], object],
) -> None:
    """Run ``meanwhile`` after the view loaded the object and before it
    saves: in ``owner.name``, which runs between the two."""
    original = getattr(owner, name)

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        meanwhile()
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapped)


def _admin_change() -> AuditEvent:
    [event] = AuditEvent.objects.filter(action=AuditAction.ADMIN_CHANGE)
    return event


@pytest.mark.django_db
def test_a_request_made_during_the_save_is_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = PartnerApplicationFactory.create(user=UserFactory.create())
    client = staff_client()
    data = {**form_data(client, application), "name": NEW_NAME}
    _before_the_save(
        monkeypatch,
        PartnerApplicationAdmin,
        "save_form",
        lambda: PartnerApplication.objects.filter(pk=application.pk).update(
            production_requested_at=timezone.now()
        ),
    )

    response = client.post(change_url(application), data)

    assert response.status_code == 302
    event = _admin_change()
    assert event.after is not None
    assert event.after["fields"] == ["name"]


@pytest.mark.django_db
def test_a_group_added_during_a_password_change_is_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = UserFactory.create()
    group = Group.objects.create(name="Made-up readers")
    client = staff_client()
    _before_the_save(
        monkeypatch,
        AdminPasswordChangeForm,
        "save",
        lambda: account.groups.add(group),
    )

    response = client.post(
        reverse("admin:auth_user_password_change", args=[account.pk]),
        {
            "usable_password": "true",
            "password1": "made-up-Passw0rd-z9n4",
            "password2": "made-up-Passw0rd-z9n4",
        },
    )

    assert response.status_code == 302
    event = _admin_change()
    assert event.after is not None
    assert event.after["fields"] == ["password"]


@pytest.mark.django_db
def test_a_permission_added_during_a_group_save_is_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = Group.objects.create(name="Made-up before")
    permission = Permission.objects.get(codename="view_auditevent")
    client = staff_client()
    _before_the_save(
        monkeypatch,
        GroupAdmin,
        "save_form",
        lambda: group.permissions.add(permission),
    )

    # The form posts the permissions the group holds after the other
    # change, so the save itself changes only the name.
    response = client.post(
        reverse("admin:auth_group_change", args=[group.pk]),
        {"name": "Made-up after", "permissions": [permission.pk]},
    )

    assert response.status_code == 302
    event = _admin_change()
    assert event.after is not None
    assert event.after["fields"] == ["name"]
    assert event.before == {
        "values": {"name": "Made-up before", "permissions": [permission.pk]}
    }


class _Collector:
    """Stands in for ``admin_audit.record_event``: the audit table refuses
    a transactional test's flush once it has a row. Keeps each call's
    arguments, and can hold the caller (with its locks) until released."""

    def __init__(self, pause: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.pause = pause
        self.reached = threading.Event()
        self.release = threading.Event()

    def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        self.reached.set()
        if self.pause:
            assert self.release.wait(timeout=20)


@pytest.mark.django_db(transaction=True)
def test_a_review_committed_while_the_save_waits_is_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real locks: a Log in with OPEN approval commits after the view read
    the application and before it saves the new name."""
    application = approved_platform()
    client = staff_client()
    data = {**form_data(client, application), "name": NEW_NAME}
    collector = _Collector()
    monkeypatch.setattr(admin_audit, "record_event", collector)
    monkeypatch.setattr(approval, "record_event", lambda **kwargs: None)
    loaded = threading.Event()
    go_on = threading.Event()

    def hold() -> None:
        loaded.set()
        assert go_on.wait(timeout=20)

    _before_the_save(monkeypatch, PartnerApplicationAdmin, "save_form", hold)
    saved: list[object] = []

    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    assert loaded.wait(timeout=20)
    approve_for_linking(application)
    go_on.set()
    saving.join(timeout=30)

    assert saved == [302]
    [call] = [c for c in collector.calls if c["action"] == AuditAction.ADMIN_CHANGE]
    assert call["after"]["fields"] == ["name"]
    application.refresh_from_db()
    assert application.linking_first_approved_at is not None
    assert application.name == NEW_NAME


@pytest.mark.django_db(transaction=True)
def test_a_review_started_after_the_save_read_waits_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real locks: once the save has read its before state, a review waits
    for the save to commit, and neither deadlocks."""
    application = approved_platform()
    client = staff_client()
    data = {**form_data(client, application), "name": NEW_NAME}
    collector = _Collector(pause=True)
    monkeypatch.setattr(admin_audit, "record_event", collector)
    monkeypatch.setattr(approval, "record_event", lambda **kwargs: None)
    saved: list[object] = []
    reviewed: list[object] = []

    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    assert collector.reached.wait(timeout=20)
    reviewing = in_thread(lambda: approve_for_linking(application), reviewed)
    waited = waits_on_a_lock()
    collector.release.set()
    saving.join(timeout=30)
    reviewing.join(timeout=30)

    assert waited
    assert saved == [302]
    assert reviewed == [None]
    [call] = [c for c in collector.calls if c["action"] == AuditAction.ADMIN_CHANGE]
    assert call["after"]["fields"] == ["name"]
    application.refresh_from_db()
    assert application.linking_first_approved_at is not None
    assert application.name == NEW_NAME
