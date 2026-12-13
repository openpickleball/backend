"""Helpers for tests of an admin save that overlaps another change (#615).

Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.approval import approve_application, approve_direct, approve_linking
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

REASON = "Made-up review reason."


def staff_client() -> Client:
    account: _User = UserFactory.create(is_staff=True, is_superuser=True, mfa=True)
    client = Client()
    client.force_login(account)
    return client


def change_url(application: PartnerApplication) -> str:
    return reverse("admin:partners_partnerapplication_change", args=[application.pk])


def form_data(client: Client, application: PartnerApplication) -> dict[str, Any]:
    """What the change page would post with nothing edited."""
    page = client.get(change_url(application))
    assert page.status_code == 200
    form = page.context["adminform"].form
    return {
        name: value
        for name, value in form.initial.items()
        if name in form.fields and value is not None
    }


def stored_row(application: PartnerApplication) -> dict[str, Any]:
    """Every stored value of the application."""
    return dict(PartnerApplication.objects.filter(pk=application.pk).values().get())


def approved_platform(**kwargs: Any) -> PartnerApplication:
    """A platform with production approval, ready for the other reviews."""
    return approve(reviewable_application(**kwargs))


def approve_production(application: PartnerApplication) -> None:
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )


def approve_for_direct(application: PartnerApplication) -> None:
    approve_direct(application, actor=reviewer(), reason=REASON)


def approve_for_linking(application: PartnerApplication) -> None:
    approve_linking(application, actor=reviewer(), reason=REASON)


def commit_before_save(
    monkeypatch: pytest.MonkeyPatch,
    application: PartnerApplication,
    meanwhile: Callable[[], object],
) -> None:
    """Make the admin save a copy of ``application``, its owner included,
    that it read before ``meanwhile`` committed.

    ``meanwhile`` runs here, before the request: run inside the change
    view, a refused save would roll it back too.
    """
    loaded = PartnerApplication.objects.select_related("user").get(pk=application.pk)
    meanwhile()
    monkeypatch.setattr(
        PartnerApplicationAdmin, "get_object", lambda *args, **kwargs: loaded
    )


class PausedRecorder:
    """Stands in for a module's ``record_event``: it records nothing (the
    audit table refuses a transactional test's flush once it has a row),
    and holds the caller's transaction, with its locks, until released."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()

    def __call__(self, **kwargs: Any) -> None:
        self.reached.set()
        assert self.release.wait(timeout=20)


def in_thread(act: Callable[[], object], outcome: list[object]) -> threading.Thread:
    """Start ``act`` on its own database connection; its result, or the
    exception it raised, is added to ``outcome``."""

    def run() -> None:
        try:
            outcome.append(act())
        except Exception as error:
            outcome.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def waits_on_a_lock(timeout: float = 10.0) -> bool:
    """True once another backend of this database waits on a lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            row = cursor.fetchone()
        if row is not None and row[0] > 0:
            return True
        time.sleep(0.05)
    return False
