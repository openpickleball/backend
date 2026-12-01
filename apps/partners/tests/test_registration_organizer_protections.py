"""Registration that names an owning Organizer gets ADR 0057's protections
(#430, the owner's decision of 2026-12-01 on PR #448).

A recent reauthentication (the step-up, after MFA and before any
lookup), a security notice to the Organizer's other active admins, and
one ``oauth_app.register`` Audit Event. A registration with no Organizer
needs none of them. Made-up data only.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_save
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import render_security_notice
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.notices import NoticeKind, SecurityNotice
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message
from apps.partners.models import PartnerApplication
from apps.partners.registration import Registration, register_application
from apps.partners.scopes import ScopeSet
from apps.public_ids.codes import CodeType, generate
from config.auth import STEP_UP_MESSAGE

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
STEP_UP = {
    "code": "reauthentication_required",
    "message": STEP_UP_MESSAGE,
    "errors": [],
}
NAME = "Made-up Secret Partner Name"


@pytest.fixture
def queued() -> Iterator[list[QueuedEmail]]:
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append(instance)

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="register-notice")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="register-notice")


def _account(*, mfa: bool = True) -> User:
    account: User = UserFactory.create(mfa=mfa)
    EmailAddress.objects.create(user=account, email=account.email, verified=True)
    return account


def _admin_of(organizer: Organizer, account: User | None = None) -> User:
    account = account or _account()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "name": NAME,
        "purpose": "Made-up purpose.",
        "requested_scope_set": "read_only",
        "security_contact_email": "security@example.org",
        "sharing_rules_accepted": True,
    }
    body.update(changes)
    return body


def _client(account: User, *, aged: int = 0) -> Client:
    client = Client()
    client.force_login(account)
    if aged:
        session = client.session
        records = session.get(AUTHENTICATION_METHODS_SESSION_KEY, [])
        for record in records:
            record["at"] = record["at"] - aged
        session[AUTHENTICATION_METHODS_SESSION_KEY] = records
        session.save()
    return client


def _post(client: Client, body: dict[str, object]) -> Any:
    return client.post(BASE, data=json.dumps(body), content_type="application/json")


def _register(account: User, organizer: Organizer | None) -> PartnerApplication:
    return register_application(
        actor=account,
        registration=Registration(
            name=NAME,
            purpose="Made-up purpose.",
            requested_scope_set=ScopeSet.SUBMITTER,
            security_contact_email="security@example.org",
            redirect_uris=(),
            organizer_code=organizer.public_code if organizer else None,
        ),
    ).application


def _register_events(application: PartnerApplication) -> list[Any]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.OAUTH_APP_REGISTER,
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
        )
    )


# The step-up.


@pytest.mark.parametrize(
    "code",
    [
        lambda organizer: organizer.public_code,
        lambda organizer: generate(CodeType.ORGANIZER),
    ],
)
def test_an_old_step_gets_403_before_any_lookup(
    code: Callable[[Organizer], str],
) -> None:
    organizer = verified_organizer()
    account = _admin_of(organizer)

    response = _post(_client(account, aged=3600), _body(organizer=code(organizer)))

    assert response.status_code == 403
    assert response.json() == STEP_UP
    assert not PartnerApplication.objects.exists()


def test_no_mfa_with_an_organizer_gets_mfa_required() -> None:
    account = _account(mfa=False)

    response = _post(
        _client(account), _body(organizer=verified_organizer().public_code)
    )

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"
    assert not PartnerApplication.objects.exists()


def test_a_recent_step_registers_with_the_organizer() -> None:
    organizer = verified_organizer()
    account = _admin_of(organizer)

    response = _post(_client(account), _body(organizer=organizer.public_code))

    assert response.status_code == 201
    assert response.json()["organizer"] == organizer.public_code


def test_no_organizer_needs_no_step_up() -> None:
    response = _post(_client(_account(mfa=False), aged=3600), _body())

    assert response.status_code == 201


# The notice.


def test_the_other_admins_get_a_notice(
    django_capture_on_commit_callbacks: Callable[..., Any],
    queued: list[QueuedEmail],
) -> None:
    organizer = verified_organizer()
    registrant = _admin_of(organizer)
    other = _admin_of(organizer)
    OrganizerMemberFactory.create(organizer=organizer, role=MemberRole.MATCH_MANAGER)

    with django_capture_on_commit_callbacks(execute=True):
        application = _register(registrant, organizer)

    assert [row.to for row in queued] == [other.email]
    (row,) = queued
    text = f"{row.subject} {row.body} {row.html}"
    assert organizer.public_code in text
    assert application.client_id not in text
    assert NAME not in text
    assert registrant.email not in text


def test_the_notice_is_clean() -> None:
    notice = SecurityNotice(
        kind=NoticeKind.APPLICATION_REGISTERED,
        scope="organizer",
        scope_id=1,
        code="G-0000-0000",
    )
    message = render_security_notice(
        "admin@example.org",
        scope=notice.scope,
        code=notice.code,
        summary=notice.summary(),
        follow_up=notice.follow_up(),
    )

    assert_clean_message(message)
    assert "partner application" in notice.summary()


def test_a_platform_registration_sends_no_notice(
    django_capture_on_commit_callbacks: Callable[..., Any],
    queued: list[QueuedEmail],
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _register(_account(), None)

    assert queued == []


# The Audit Event.


def test_one_register_event_with_only_the_code_and_the_set() -> None:
    organizer = verified_organizer()
    account = _admin_of(organizer)

    application = _register(account, organizer)

    (event,) = _register_events(application)
    assert event.actor_user_id == account.pk
    assert event.after == {
        "organizer": organizer.public_code,
        "requested_scope_set": ScopeSet.SUBMITTER,
    }
    assert NAME not in json.dumps([event.before, event.after])


def test_a_platform_registration_records_no_event() -> None:
    application = _register(_account(), None)

    assert _register_events(application) == []
