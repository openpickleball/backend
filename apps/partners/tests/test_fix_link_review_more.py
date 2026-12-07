"""Review round 1 on Log in with OPEN (issue #75): the admin, the logs,
the sweep, and the consent path parameter.

- Once an application has a Log in with OPEN approval, or a pending
  first one, its redirect URIs and client type are read-only in the admin:
  the linking review relied on them.
- The consent handle never reaches a log line or a Sentry event.
- The daily sweep deletes expired link requests even when
  django-oauth-toolkit's ``clear_expired()`` fails.
- The OpenAPI document shows the handle's length and pattern.

Made-up data only.
"""

import json
from typing import Any, cast

import pytest
from django.test import Client
from django.urls import reverse
from sentry_sdk.types import Event, SpanJSON

from apps.accounts.tests.factories import UserFactory
from apps.partners import linking, tasks
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.factories import (
    approved_application,
    linking_application,
)
from config import sentry as open_sentry
from config.api import api

pytestmark = pytest.mark.django_db

HANDLE = "Zq3xW9vB2nL5kR8tY1uP4sD7fG0hJ6mC-_aE2iO5oUx"
CHANGE = "admin:partners_partnerapplication_change"


# Finding 8: the linking review's fields are read-only


def _form_fields(application: PartnerApplication) -> set[str]:
    superuser = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    response = client.get(reverse(CHANGE, args=[application.pk]))
    assert response.status_code == 200
    return set(response.context["adminform"].form.fields)


def test_a_linking_approved_application_locks_redirect_uris_and_client_type() -> None:
    fields = _form_fields(linking_application())

    assert not {"redirect_uris", "client_type"} & fields


def test_a_pending_first_linking_approval_locks_them_too() -> None:
    application = approved_application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_first_approved_at=application.approved_at,
        linking_first_approved_by=application.approved_by,
    )
    application.refresh_from_db()

    fields = _form_fields(application)

    assert not {"redirect_uris", "client_type"} & fields


# Finding 9: the consent handle is never logged


@pytest.fixture
def lines(capsys: pytest.CaptureFixture[str]) -> Any:
    def read() -> str:
        return capsys.readouterr().out

    capsys.readouterr()
    return read


@pytest.mark.parametrize("suffix", ["", "/approve", "/deny"])
def test_a_refused_consent_request_logs_no_handle(lines: Any, suffix: str) -> None:
    method = Client().post if suffix else Client().get

    response = method(f"/api/v1/me/link-requests/{HANDLE}{suffix}")

    assert response.status_code in {401, 403}
    out = lines()
    assert out
    assert HANDLE not in out
    assert "/api/v1/me/link-requests/" in out


def test_a_sentry_event_url_has_no_handle() -> None:
    event = {
        "request": {
            "method": "POST",
            "url": f"https://api.example.org/api/v1/me/link-requests/{HANDLE}/approve",
        }
    }

    scrubbed = open_sentry.scrub_event(cast(Event, event))

    assert HANDLE not in json.dumps(scrubbed)
    assert str(cast(dict[str, Any], scrubbed)["request"]["url"]).startswith(
        "https://api.example.org/api/v1/me/link-requests/"
    )


def test_a_sentry_span_has_no_handle() -> None:
    span = {
        "trace_id": "0" * 32,
        "span_id": "1" * 16,
        "name": "/api/v1/me/link-requests/{handle}",
        "status": "ok",
        "is_segment": False,
        "start_timestamp": 1.0,
        "attributes": {
            "sentry.op": "http.server",
            "url.full": f"https://api.example.org/api/v1/me/link-requests/{HANDLE}",
            "url.path": f"/api/v1/me/link-requests/{HANDLE}/deny",
        },
    }

    scrubbed = open_sentry.before_send_span(cast(SpanJSON, span), {})

    assert HANDLE not in json.dumps(scrubbed)
    path = str(cast(dict[str, Any], scrubbed)["attributes"]["url.path"])
    assert path.startswith("/api/v1/me/link-requests/")


# Finding 10: the sweep does not depend on clear_expired


class MadeUpError(Exception):
    pass


def test_the_sweep_deletes_link_requests_when_clear_expired_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from django.utils import timezone

    account = UserFactory.create()
    application = linking_application()
    linking.create_link_request(
        account=account,
        application=application,
        redirect_uri=application.redirect_uris,
        scopes=["profile:read"],
        state="",
        code_challenge="E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
    )
    LinkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    def fail() -> None:
        raise MadeUpError("made-up detail")

    monkeypatch.setattr(tasks, "clear_expired", fail)

    with pytest.raises(tasks.ClearTokensFailed):
        tasks.clear_expired_tokens.run()

    assert not LinkRequest.objects.exists()


# Finding 12: the handle's shape in the OpenAPI document


def test_the_handle_parameter_shows_its_length_and_pattern() -> None:
    schema = api.get_openapi_schema()
    paths = schema["paths"]
    found = 0
    for path, operations in paths.items():
        if "/me/link-requests/{handle}" not in path:
            continue
        for operation in operations.values():
            (parameter,) = [p for p in operation["parameters"] if p["name"] == "handle"]
            assert parameter["schema"]["maxLength"] == 43
            assert parameter["schema"]["pattern"] == "^[A-Za-z0-9_-]+$"
            found += 1
    assert found == 3
