"""The admin's before read holds the saved row until the save commits
(#630).

An admin that takes no lock of its own (the Group admin): once the save
has read its before state, another change to the row waits for the save
to commit, so nothing can commit between that read and the save's write.
Made-up data only.
"""

import threading
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.db.models import Model
from django.urls import reverse

from apps.audit import admin_audit
from apps.audit.models import AuditAction
from apps.partners.tests.admin_overlap import in_thread, staff_client, waits_on_a_lock


@pytest.mark.django_db(transaction=True)
def test_a_change_after_the_before_read_waits_for_the_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = Group.objects.create(name="Made-up before")
    client = staff_client()
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        admin_audit, "record_event", lambda **kwargs: calls.append(kwargs)
    )
    read = threading.Event()
    go_on = threading.Event()
    original_state = admin_audit._state

    def state(obj: Model) -> dict[str, Any]:
        result = original_state(obj)
        target = admin_audit._save_target.get()
        if target is not None and target.read and not read.is_set():
            # The receiver's read, under its lock: hold the save here.
            read.set()
            assert go_on.wait(timeout=20)
        return result

    monkeypatch.setattr(admin_audit, "_state", state)
    saved: list[object] = []
    changed: list[object] = []

    saving = in_thread(
        lambda: (
            client.post(
                reverse("admin:auth_group_change", args=[group.pk]),
                {"name": "Made-up after"},
            ).status_code
        ),
        saved,
    )
    assert read.wait(timeout=20)
    changing = in_thread(
        lambda: Group.objects.filter(pk=group.pk).update(name="Made-up other"),
        changed,
    )
    waited = waits_on_a_lock()
    go_on.set()
    saving.join(timeout=30)
    changing.join(timeout=30)

    assert waited
    assert saved == [302]
    assert changed == [1]
    [call] = [c for c in calls if c["action"] == AuditAction.ADMIN_CHANGE]
    assert call["after"]["fields"] == ["name"]
    assert call["before"] == {"values": {"name": "Made-up before", "permissions": []}}
    group.refresh_from_db()
    assert group.name == "Made-up other"
