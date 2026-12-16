"""A staff save that gives an Organizer's application to a member of that
Organizer while the member is being deleted waits for the deletion and
is then refused, never a server error (#633).

Real locks: the deletion holds the Account and then wants the
Organizer, and the save must not hold the Organizer and then want the
Account. Made-up data only.
"""

import threading
from typing import Any

import pytest

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit, services
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    change_url,
    form_data,
    in_thread,
    staff_client,
    stored_row,
    waits_on_a_lock,
)
from apps.partners.tests.factories import PartnerApplicationFactory


@pytest.mark.django_db(transaction=True)
def test_an_owner_change_to_a_member_being_deleted_waits_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organizer: Organizer = OrganizerFactory.create()
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=member, role=MemberRole.ADMIN
    )
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=UserFactory.create(), organizer=organizer
    )
    client = staff_client()
    data = {**form_data(client, application), "user": member.pk}
    before = stored_row(application)
    # Pause the deletion once it holds the Account, before it locks the
    # Organizers.
    reached = threading.Event()
    release = threading.Event()
    lock_organizers = deletion._lock_organizers

    def paused_lock_organizers(account: Any) -> None:
        reached.set()
        assert release.wait(timeout=20)
        lock_organizers(account)

    monkeypatch.setattr(deletion, "_lock_organizers", paused_lock_organizers)
    monkeypatch.setattr(deletion, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    deleted: list[object] = []
    saved: list[object] = []

    deleting = in_thread(
        lambda: delete_account(member, actor=member).account_kept, deleted
    )
    assert reached.wait(timeout=20)
    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    waited = waits_on_a_lock()
    release.set()
    deleting.join(timeout=30)
    saving.join(timeout=30)

    assert waited
    assert len(deleted) == 1
    assert isinstance(deleted[0], bool)
    assert saved == [403]
    assert stored_row(application) == before
