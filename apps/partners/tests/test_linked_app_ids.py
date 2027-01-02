"""A linked app's public id, and the limits of listing and removing one
(issue #944, ADR 0191).

An AI assistant's client id can be a web address, so each linked app has a
simple id that the removal takes. The list and the removal have limits of
their own, per session, so a player can always remove an app. Made-up data
only.
"""

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import pytest
from django.test import Client

from apps.accounts.tests.headless import csrf_header
from apps.audit.models import AuditEvent
from apps.partners.linked_apps import public_app_id
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.assistant_flow import live_tokens, stored_tokens
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import signed_in
from apps.players.tests.factories import PlayerFactory
from config.throttling import DAY, FixedWindowThrottle

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

LINKED_APPS = "/api/v1/me/linked-apps"
ADDRESS = "https://assistant.example.com/oauth/client?made=up"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    now = float(20_833 * DAY + 30)
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: now))


@pytest.fixture
def account() -> "_User":
    account: _User = PlayerFactory.create().account
    return account


def _linked(application: PartnerApplication, account: "_User") -> PartnerApplication:
    scope = "players:read" if application.is_assistant else "profile:read"
    stored_tokens(application, scope, account)
    return application


def _remove(client: Client, app: str) -> Any:
    return client.delete(f"{LINKED_APPS}/{app}", headers=csrf_header(client))


def _ids(client: Client) -> list[str]:
    response = client.get(LINKED_APPS)
    assert response.status_code == 200, response.content
    return [item["id"] for item in response.json()]


# The id.


def test_each_linked_app_has_an_id_that_is_no_row_id(account: "_User") -> None:
    apps = [_linked(linking_application(), account) for _ in range(2)]
    client = signed_in(account)

    ids = _ids(client)

    assert len(set(ids)) == 2
    for value, application in zip(ids, apps, strict=True):
        assert re.fullmatch(r"[0-9a-f]{32}", value)
        assert value != application.client_id
    assert _ids(client) == ids


def test_an_assistant_whose_client_id_is_an_address_is_removed_by_its_id(
    account: "_User",
) -> None:
    assistant = _linked(assistant_application(client_id=ADDRESS), account)
    platform = _linked(linking_application(), account)
    client = signed_in(account)
    shown = {item["application"]: item["id"] for item in client.get(LINKED_APPS).json()}

    assert _remove(client, shown[ADDRESS]).status_code == 204

    assert live_tokens(assistant) == 0
    assert live_tokens(platform) == 2
    assert _ids(client) == [shown[platform.client_id]]


def test_the_client_id_still_works(account: "_User") -> None:
    platform = _linked(linking_application(), account)
    assistant = _linked(assistant_application(client_id=ADDRESS), account)
    client = signed_in(account)

    assert _remove(client, platform.client_id).status_code == 204
    assert _remove(client, quote(ADDRESS, safe="")).status_code == 204

    assert live_tokens(platform) == live_tokens(assistant) == 0


def test_every_app_that_cannot_be_removed_is_the_same_404(account: "_User") -> None:
    others = _linked(linking_application(), PlayerFactory.create().account)
    own = _linked(linking_application(), account)
    unlinked = linking_application()
    client = signed_in(account)
    events = AuditEvent.objects.count()

    for app in (
        public_app_id(others),
        public_app_id(unlinked),
        "0" * 32,
        public_app_id(own).upper(),
        public_app_id(own)[:-1],
        str(own.pk),
        "x" * 300,
        "%00",
        "a%2Fb/",
    ):
        response = _remove(client, app)
        assert response.status_code == 404, app
        assert response.json() == NOT_FOUND

    assert live_tokens(others) == live_tokens(own) == 2
    assert AuditEvent.objects.count() == events


def test_a_lapsed_consent_gives_no_id_to_remove(account: "_User") -> None:
    assistant = _linked(assistant_application(), account)
    client = signed_in(account)
    [shown] = _ids(client)
    assert _remove(client, shown).status_code == 204

    assert _remove(client, shown).status_code == 404
    assert not LinkConsent.objects.filter(application=assistant).exists()


# The limits.


def _throttled(response: Any) -> None:
    assert response.status_code == 429, response.content
    assert response.json()["code"] == "throttled"
    assert int(response["Retry-After"]) >= 1


def test_listing_and_removing_work_past_the_accounts_limit(
    account: "_User", settings: Any
) -> None:
    settings.API_ACCOUNT_THROTTLE_PER_MINUTE = 1
    _linked(linking_application(), account)
    client = signed_in(account)
    assert client.get("/api/v1/accounts/me").status_code == 200
    _throttled(client.get("/api/v1/accounts/me"))

    [shown] = _ids(client)
    assert _remove(client, shown).status_code == 204


def test_another_session_cannot_use_up_the_removals(
    account: "_User", settings: Any
) -> None:
    settings.API_LINKED_APPS_THROTTLE_PER_MINUTE = 2
    _linked(linking_application(), account)
    other, client = signed_in(account), signed_in(account)
    for _ in range(2):
        assert _remove(other, "made-up").status_code == 404
        assert other.get(LINKED_APPS).status_code == 200
    _throttled(_remove(other, "made-up"))
    _throttled(other.get(LINKED_APPS))

    [shown] = _ids(client)
    assert _remove(client, shown).status_code == 204


@pytest.mark.parametrize("window", ["MINUTE", "DAY"])
def test_listing_and_removing_have_a_limit_each(
    account: "_User", settings: Any, window: str
) -> None:
    setattr(settings, f"API_LINKED_APPS_THROTTLE_PER_{window}", 1)
    _linked(linking_application(), account)
    client = signed_in(account)
    [shown] = _ids(client)
    _throttled(client.get(LINKED_APPS))

    assert _remove(client, shown).status_code == 204
    _throttled(_remove(client, shown))


def test_no_counter_holds_the_session_key(
    account: "_User", monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[str] = []
    original = FixedWindowThrottle._count

    def count(self: FixedWindowThrottle, key: str, timeout: int) -> int:
        keys.append(key)
        return original(self, key, timeout)

    monkeypatch.setattr(FixedWindowThrottle, "_count", count)
    client = signed_in(account)

    assert client.get(LINKED_APPS).status_code == 200

    assert keys
    for key in keys:
        assert str(client.session.session_key) not in key
        assert key.startswith("throttle:linked_apps:")
