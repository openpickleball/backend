"""The webhook endpoint service (#84): its rules, locks, and Audit Events."""

import json
from datetime import timedelta

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.test import override_settings
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.outbound_http.client import RefusalReason
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approved_application
from apps.public_ids.codes import CodeType, generate
from apps.webhooks import services
from apps.webhooks.models import WebhookEndpoint, WebhookEventType
from apps.webhooks.tests.factories import URL, URL_MARKER, WebhookEndpointFactory
from apps.webhooks.tests.resolver import FakeResolver, uncounted

pytestmark = pytest.mark.django_db

OTHER_URL = f"https://other.example.com/{URL_MARKER}"


def _events() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(WebhookEndpoint)
        ).order_by("pk")
    )


def _create(application: PartnerApplication) -> services.IssuedSecret:
    return services.create_endpoint(
        application,
        url=URL,
        events=[WebhookEventType.MATCH_CONFIRMED],
        before_lookup=uncounted,
    )


# Create


def test_create_stores_the_endpoint_and_returns_its_secret() -> None:
    application = approved_application()

    issued = services.create_endpoint(
        application,
        url=URL,
        events=[WebhookEventType.MATCH_DELETED, WebhookEventType.RATING_UPDATED],
        before_lookup=uncounted,
    )

    stored = WebhookEndpoint.objects.get()
    assert stored.application_id == application.pk
    assert stored.url == URL
    assert stored.secret == issued.secret
    # One fixed order, whatever the caller sent.
    assert stored.events == ["rating.updated", "match.deleted"]
    assert stored.is_active
    assert issued.secret not in repr(issued)


def test_create_records_one_event_by_the_application() -> None:
    application = approved_application()

    issued = _create(application)

    (event,) = _events()
    assert event.action == AuditAction.WEBHOOK_CREATE
    assert event.actor_application_id == application.pk
    assert event.actor_user_id is None
    assert event.target_object_id == str(issued.endpoint.pk)
    assert event.before is None
    assert event.after == {"events": ["match.confirmed"], "active": True}


def test_create_refuses_a_url_the_client_refuses(
    webhook_resolver: FakeResolver,
) -> None:
    webhook_resolver.refused_hosts["hooks.example.com"] = RefusalReason.ADDRESS

    with pytest.raises(services.InvalidURL) as caught:
        _create(approved_application())

    assert str(caught.value) == services.INVALID_URL_MESSAGE
    assert not WebhookEndpoint.objects.exists()
    assert _events() == []


@override_settings(WEBHOOK_ENDPOINTS_PER_APPLICATION=1)
def test_the_limit_counts_one_application_only() -> None:
    WebhookEndpointFactory.create()
    application = approved_application()
    _create(application)

    with pytest.raises(services.LimitReached):
        _create(application)

    assert WebhookEndpoint.objects.filter(application=application).count() == 1
    assert len(_events()) == 1


# The application, read again under its lock


def _suspend(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=timezone.now()
    )


@pytest.mark.parametrize("change", ["create", "update", "delete", "rotate", "test"])
def test_a_suspension_that_commits_first_wins(change: str) -> None:
    endpoint = WebhookEndpointFactory.create()
    # The request's copy, loaded by PartnerAuth before the suspension.
    application = PartnerApplication.objects.get(pk=endpoint.application_id)
    _suspend(application)

    with pytest.raises(services.ApplicationNotApproved):
        _change(change, application, endpoint.public_code)

    _assert_unchanged(endpoint)


@pytest.mark.parametrize("change", ["create", "update", "delete", "rotate", "test"])
def test_a_scope_set_without_the_scope_wins(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = WebhookEndpointFactory.create()
    # Such as a narrowing to results only (#678) while the request runs.
    monkeypatch.setattr(services, "scopes_for", lambda application: frozenset())

    with pytest.raises(services.ScopeLost):
        _change(change, endpoint.application, endpoint.public_code)

    _assert_unchanged(endpoint)


def _change(change: str, application: PartnerApplication, code: str) -> None:
    match change:
        case "create":
            _create(application)
        case "update":
            services.update_endpoint(
                application, code, url=OTHER_URL, active=False, before_lookup=uncounted
            )
        case "delete":
            services.delete_endpoint(application, code)
        case "test":
            with override_settings(OPEN_SANDBOX=True, DEBUG=True):
                services.send_test_event(
                    application, code, WebhookEventType.MATCH_CONFIRMED
                )
        case _:
            services.rotate_secret(application, code)


def _assert_unchanged(endpoint: WebhookEndpoint) -> None:
    stored = WebhookEndpoint.objects.get()
    assert (stored.pk, stored.secret) == (endpoint.pk, endpoint.secret)
    assert stored.is_active
    assert _events() == []


# Update


def test_update_changes_what_is_given_and_records_it() -> None:
    endpoint = WebhookEndpointFactory.create()

    updated = services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        url=OTHER_URL,
        events=[WebhookEventType.MATCH_UPDATED, WebhookEventType.MATCH_CONFIRMED],
        active=False,
        before_lookup=uncounted,
    )

    stored = WebhookEndpoint.objects.get()
    assert stored.url == updated.url == OTHER_URL
    assert stored.events == ["match.confirmed", "match.updated"]
    assert stored.disabled_at is not None
    assert stored.secret == endpoint.secret
    (event,) = _events()
    assert event.action == AuditAction.WEBHOOK_UPDATE
    assert event.actor_application_id == endpoint.application_id
    assert event.before == {"events": ["match.confirmed"], "active": True}
    assert event.after == {
        "events": ["match.confirmed", "match.updated"],
        "active": False,
        "url_changed": True,
    }


def test_turning_an_endpoint_on_again_clears_disabled_at() -> None:
    endpoint = WebhookEndpointFactory.create(disabled_at=timezone.now())

    services.update_endpoint(
        endpoint.application, endpoint.public_code, active=True, before_lookup=uncounted
    )

    assert WebhookEndpoint.objects.get().disabled_at is None


def _resting() -> WebhookEndpoint:
    """An endpoint that failed three times in a row (#86)."""
    endpoint: WebhookEndpoint = WebhookEndpointFactory.create(
        failures_in_a_row=3, resting_until=timezone.now() + timedelta(minutes=4)
    )
    return endpoint


@pytest.mark.parametrize("change", ["url", "on"])
def test_a_new_url_or_turning_it_on_ends_an_endpoints_rest(change: str) -> None:
    """The partner fixed something, so the next event goes at once."""
    endpoint = _resting()
    if change == "on":
        WebhookEndpoint.objects.update(disabled_at=timezone.now())

    services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        url="https://hooks.example.com/fixed" if change == "url" else None,
        active=True if change == "on" else None,
        before_lookup=uncounted,
    )

    endpoint.refresh_from_db()
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)
    [event] = _events()
    assert event.after is not None
    assert set(event.after) == {"events", "active", "url_changed"}


def _off_by_open() -> WebhookEndpoint:
    """An endpoint OPEN turned off after three days of failures (#87)."""
    now = timezone.now()
    endpoint: WebhookEndpoint = WebhookEndpointFactory.create(
        disabled_at=now,
        disabled_by_open=True,
        failing_since=now - timedelta(hours=73),
        failures_in_a_row=3,
        resting_until=now + timedelta(minutes=4),
    )
    return endpoint


def test_turning_on_an_endpoint_open_turned_off_clears_everything() -> None:
    endpoint = _off_by_open()

    services.update_endpoint(
        endpoint.application, endpoint.public_code, active=True, before_lookup=uncounted
    )

    stored = WebhookEndpoint.objects.get()
    assert stored.is_active
    assert stored.disabled_by_open is False
    assert stored.failing_since is None
    assert (stored.failures_in_a_row, stored.resting_until) == (0, None)
    (event,) = _events()
    assert event.action == AuditAction.WEBHOOK_UPDATE
    assert event.actor_application_id == endpoint.application_id


def test_a_new_url_starts_the_time_again_and_turns_nothing_on() -> None:
    endpoint = _off_by_open()

    services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        url=OTHER_URL,
        before_lookup=uncounted,
    )

    stored = WebhookEndpoint.objects.get()
    assert stored.failing_since is None
    assert stored.is_off_by_open


def test_a_partners_own_turn_off_is_not_opens() -> None:
    """Also when the release before #87 turned the endpoint on again and
    left the mark."""
    endpoint = WebhookEndpointFactory.create(disabled_by_open=True)

    services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        active=False,
        before_lookup=uncounted,
    )

    stored = WebhookEndpoint.objects.get()
    assert not stored.is_active
    assert not stored.is_off_by_open


def test_any_other_update_keeps_an_endpoints_rest() -> None:
    endpoint = _resting()
    since = timezone.now() - timedelta(hours=9)
    WebhookEndpoint.objects.update(failing_since=since)

    services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        url=endpoint.url,
        events=list(WebhookEventType),
        active=True,
        before_lookup=uncounted,
    )

    endpoint.refresh_from_db()
    assert endpoint.failures_in_a_row == 3
    assert endpoint.resting_until is not None
    assert endpoint.failing_since == since


def test_an_update_that_changes_nothing_records_and_resolves_nothing(
    webhook_resolver: FakeResolver,
) -> None:
    disabled_at = timezone.now() - timedelta(days=1)
    endpoint = WebhookEndpointFactory.create(disabled_at=disabled_at)

    services.update_endpoint(
        endpoint.application,
        endpoint.public_code,
        url=URL,
        events=[WebhookEventType.MATCH_CONFIRMED],
        active=False,
        before_lookup=uncounted,
    )

    assert WebhookEndpoint.objects.get().disabled_at == disabled_at
    assert _events() == []
    assert webhook_resolver.checked == []


def test_update_checks_a_new_url_and_keeps_the_old_one_when_refused(
    webhook_resolver: FakeResolver,
) -> None:
    webhook_resolver.refused_hosts["other.example.com"] = RefusalReason.DNS
    endpoint = WebhookEndpointFactory.create()

    with pytest.raises(services.InvalidURL):
        services.update_endpoint(
            endpoint.application,
            endpoint.public_code,
            url=OTHER_URL,
            active=False,
            before_lookup=uncounted,
        )

    stored = WebhookEndpoint.objects.get()
    assert stored.url == URL
    assert stored.is_active
    assert _events() == []


def test_a_url_is_never_resolved_inside_a_service_transaction(
    webhook_resolver: FakeResolver,
) -> None:
    issued = _create(approved_application())
    services.update_endpoint(
        issued.endpoint.application,
        issued.endpoint.public_code,
        url=OTHER_URL,
        before_lookup=uncounted,
    )

    # The test's own transaction, and no savepoint of the service's.
    assert webhook_resolver.depths == [0, 0]


# A change and its Audit Event are written together


@pytest.mark.parametrize("change", ["create", "update", "delete", "rotate"])
def test_a_change_rolls_back_when_its_event_cannot_be_written(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = WebhookEndpointFactory.create()

    def fail(**kwargs: object) -> None:
        raise DatabaseError("made up")

    monkeypatch.setattr(services, "record_event", fail)

    with pytest.raises(DatabaseError, match="made up"):
        _change(change, endpoint.application, endpoint.public_code)

    _assert_unchanged(endpoint)
    assert WebhookEndpoint.objects.get().url == URL


# Another application's endpoint


@pytest.mark.parametrize("change", ["update", "delete", "rotate"])
@pytest.mark.parametrize("known", [True, False])
def test_another_applications_endpoint_is_not_found_and_nothing_is_resolved(
    change: str, known: bool, webhook_resolver: FakeResolver
) -> None:
    endpoint = WebhookEndpointFactory.create()
    code = endpoint.public_code if known else generate(CodeType.WEBHOOK_ENDPOINT)
    other = approved_application()

    with pytest.raises(services.NotFound):
        _change(change, other, code)

    assert webhook_resolver.checked == []
    _assert_unchanged(endpoint)


# Delete


def test_delete_removes_the_row_and_keeps_its_event() -> None:
    endpoint = WebhookEndpointFactory.create()
    pk = endpoint.pk

    services.delete_endpoint(endpoint.application, endpoint.public_code)

    assert not WebhookEndpoint.objects.exists()
    (event,) = _events()
    assert event.action == AuditAction.WEBHOOK_DELETE
    assert event.target_object_id == str(pk)
    assert event.before == {"events": ["match.confirmed"], "active": True}
    assert event.after is None


# Rotate, and the secrets to sign with


def test_a_rotation_keeps_the_old_secret_for_the_overlap() -> None:
    endpoint = WebhookEndpointFactory.create()
    start = timezone.now()

    issued = services.rotate_secret(endpoint.application, endpoint.public_code)

    stored = WebhookEndpoint.objects.get()
    assert stored.secret == issued.secret != endpoint.secret
    assert stored.previous_secret == endpoint.secret
    expires = stored.previous_secret_expires_at
    assert expires is not None
    assert abs(expires - start - timedelta(hours=24)) < timedelta(minutes=1)
    assert services.signing_secrets(stored) == (issued.secret, endpoint.secret)
    assert services.signing_secrets(stored, at=expires) == (issued.secret,)


def test_signing_secrets_is_the_one_secret_without_a_rotation() -> None:
    endpoint = WebhookEndpointFactory.create()

    assert services.signing_secrets(endpoint) == (endpoint.secret,)


def test_a_second_rotation_keeps_only_the_secret_it_replaced() -> None:
    endpoint = WebhookEndpointFactory.create()
    first = services.rotate_secret(endpoint.application, endpoint.public_code)
    second = services.rotate_secret(endpoint.application, endpoint.public_code)

    secrets = services.signing_secrets(WebhookEndpoint.objects.get())

    assert secrets == (second.secret, first.secret)


@override_settings(WEBHOOK_SECRET_OVERLAP_HOURS=0)
def test_no_overlap_ends_the_old_secret_at_once() -> None:
    endpoint = WebhookEndpointFactory.create(
        previous_secret="made-up-older-secret",
        previous_secret_expires_at=timezone.now() + timedelta(hours=1),
    )

    issued = services.rotate_secret(endpoint.application, endpoint.public_code)

    stored = WebhookEndpoint.objects.get()
    assert stored.previous_secret is None
    assert stored.previous_secret_expires_at is None
    assert services.signing_secrets(stored) == (issued.secret,)


def test_a_rotation_records_when_the_old_secret_ends() -> None:
    endpoint = WebhookEndpointFactory.create()

    issued = services.rotate_secret(endpoint.application, endpoint.public_code)

    (event,) = _events()
    assert event.action == AuditAction.WEBHOOK_SECRET_ROTATE
    assert event.before == {"overlap_ends_at": None}
    assert event.after is not None
    assert event.after["overlap_ends_at"] is not None
    stored = json.dumps([event.before, event.after])
    assert issued.secret not in stored
    assert endpoint.secret not in stored


# The application's owner deletes their Account


def test_account_deletion_keeps_the_applications_endpoints() -> None:
    owner = UserFactory.create()
    application = approved_application(ScopeSet.READ_ONLY, user=owner)
    endpoint = WebhookEndpointFactory.create(application=application)

    delete_account(owner, actor=owner)

    assert WebhookEndpoint.objects.get().pk == endpoint.pk
