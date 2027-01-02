"""No sign-in request makes OPEN fetch an address (issue #943, ADR 0159).

Anybody can send any client id to the authorize, token, and revoke
endpoints. A web address there is only a name: OPEN looks it up among its
applications, and never asks the address or creates an application for it.
Every way to the network fails these tests. Made-up data only.
"""

import importlib
import socket
from datetime import timedelta
from typing import Any, NoReturn

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

from apps.outbound_http import client as outbound_client
from apps.partners import client_documents
from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    SCOPE,
    exchange,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.client_document_host import ADDRESS
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
)
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    approve,
    authorize_url,
    basic_auth,
    consent_handle,
    pkce,
    query,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

UNKNOWN = [
    "made-up-unknown",
    ADDRESS,
    "https://assistant.example.com",
    "http://assistant.example.com/a",
    "https://127.0.0.1/a",
    "HTTPS://assistant.example.com/a",
]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetched(*args: Any, **kwargs: Any) -> NoReturn:
        pytest.fail("A sign-in request went to the network.")

    resolve = socket.getaddrinfo

    def resolved(host: Any, *args: Any, **kwargs: Any) -> Any:
        # The tests' own Postgres and Valkey.
        if host in ("localhost", "127.0.0.1", b"localhost", b"127.0.0.1"):
            return resolve(host, *args, **kwargs)
        fetched()

    monkeypatch.setattr(outbound_client, "request", fetched)
    monkeypatch.setattr(client_documents, "request", fetched)
    monkeypatch.setattr(client_documents, "_get", fetched)
    monkeypatch.setattr(
        importlib.import_module("oauth2_provider.cimd").SafeMetadataFetcher,
        "fetch",
        fetched,
    )
    monkeypatch.setattr(socket, "getaddrinfo", resolved)


def test_the_librarys_own_fetch_is_off() -> None:
    assert settings.OAUTH2_PROVIDER["CIMD_ENABLED"] is False


@pytest.mark.parametrize("client_id", UNKNOWN)
@pytest.mark.parametrize("grant_type", ["authorization_code", "refresh_token"])
def test_an_unknown_client_id_is_only_unknown(client_id: str, grant_type: str) -> None:
    data = {
        "grant_type": grant_type,
        "client_id": client_id,
        "code": "made-up",
        "refresh_token": "made-up",
        "code_verifier": "x" * 43,
        "redirect_uri": LINKING_REDIRECT_URI,
        "token": "made-up",
    }

    for url in (TOKEN_URL, REVOKE_URL):
        for extra in ({}, {"client_secret": "made-up"}):
            assert Client().post(url, {**data, **extra}).status_code == 401
        basic = Client().post(
            url, data, headers={"Authorization": basic_auth(client_id)}
        )
        assert basic.status_code in (400, 401)
    assert not PartnerApplication.objects.exists()


@pytest.mark.parametrize("client_id", UNKNOWN)
def test_authorize_with_an_unknown_client_id_gets_the_fixed_page(
    client_id: str,
) -> None:
    application = assistant_application()
    browser = signed_in(PlayerFactory.create().account)

    for address in (LINKING_REDIRECT_URI, ADDRESS):
        response = browser.get(
            authorize_url(
                application, scope=SCOPE, client_id=client_id, redirect_uri=address
            )
        )
        assert response.status_code == 400
        assert "Location" not in response.headers

    assert PartnerApplication.objects.count() == 1


def _known(**changes: Any) -> PartnerApplication:
    application = assistant_application(client_id=ADDRESS)
    if changes:
        PartnerApplication.objects.filter(pk=application.pk).update(**changes)
    return application


@pytest.mark.parametrize("stale", [False, True])
def test_a_known_address_signs_in_without_being_read(stale: bool) -> None:
    """Even a row that the library would read again, were its own feature
    on."""
    application = _known(
        **(
            {
                "registration_source": "cimd",
                "cimd_expires_at": timezone.now() - timedelta(days=1),
            }
            if stale
            else {}
        )
    )
    browser = signed_in(PlayerFactory.create().account)
    verifier, challenge = pkce()
    page = browser.get(authorize_url(application, challenge, scope=SCOPE))
    answer = query(approve(browser, consent_handle(page)).json()["redirect_to"])

    issued = exchange(application, answer["code"][0], verifier)
    assert issued.status_code == 200, issued.content
    renewed = refresh(application, issued.json()["refresh_token"])
    assert renewed.status_code == 200, renewed.content
    raw = renewed.json()["refresh_token"]
    assert post(application, REVOKE_URL, token=raw).status_code == 200
    assert PartnerApplication.objects.count() == 1


def test_a_known_address_that_is_refused_is_not_read() -> None:
    application = _known(
        approved_at=None,
        approved_by=None,
        linking_approved_at=None,
        linking_approved_by=None,
    )
    code, verifier = stored_code(application)
    _, raw = stored_tokens(application)

    assert exchange(application, code, verifier).status_code == 401
    assert refresh(application, raw).status_code == 401
    assert refresh(application, raw, client_secret=LINKING_SECRET).status_code == 401
    assert post(application, REVOKE_URL, token=raw).status_code == 401
    browser = signed_in(PlayerFactory.create().account)
    assert browser.get(authorize_url(application, scope=SCOPE)).status_code == 400
