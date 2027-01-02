"""Defects the first review of the AI assistant sign-in rules found (issue
#943, ADR 0159). Made-up data only.
"""

from typing import Any
from urllib.parse import quote

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.headless import csrf_header
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import (
    ApprovalRefused,
    approve_application,
    read_client_document,
    reject_application,
    revoke_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import request_production_access
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    AccessToken,
    exchange,
    live_tokens,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.client_document_host import (
    ADDRESS,
    RETURN_ADDRESS,
    FakeDocumentHost,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
    linking_application,
    reviewer,
)
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    basic_auth,
    player_tokens,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory
from config.throttling import DAY, MINUTE, FixedWindowThrottle

pytestmark = pytest.mark.django_db

NOW = float(20_833 * DAY + 30)
REASON = "Made-up review reason."


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))


@pytest.fixture
def assistant() -> PartnerApplication:
    return assistant_application()


# A used refresh token from an address over its limit.


def _family(application: PartnerApplication) -> tuple[str, str]:
    """The used refresh token and the live one of one player's sign-in."""
    code, verifier = stored_code(application)
    used = exchange(application, code, verifier).json()["refresh_token"]
    live = refresh(application, used).json()["refresh_token"]
    return used, live


def _fill_the_address(application: PartnerApplication, settings: Any) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 2
    for _ in range(2):
        assert refresh(application, "made-up").status_code == 400
    assert refresh(application, "made-up").status_code == 429


def test_a_replay_ends_its_family_from_an_address_over_its_limit(
    assistant: PartnerApplication, settings: Any
) -> None:
    used, live = _family(assistant)
    _, other = stored_tokens(assistant)
    _fill_the_address(assistant, settings)
    assert live_tokens(assistant) == 4

    replay = refresh(assistant, used)

    assert replay.status_code == 400, replay.content
    assert replay.json()["error"] == "invalid_grant"
    # Only that family, and nothing was issued.
    assert live_tokens(assistant) == 2
    assert refresh(assistant, live).status_code == 429
    assert refresh(assistant, other).status_code == 200
    # Once: the family has ended.
    assert refresh(assistant, used).status_code == 429


def test_a_replay_counts_by_address_as_before(assistant: PartnerApplication) -> None:
    used, _ = _family(assistant)

    assert refresh(assistant, used).status_code == 400

    key = f"throttle:oauth:minute:unknown:{int(NOW // MINUTE)}"
    assert cache.get(key) == 1


@pytest.mark.parametrize(
    ("extra", "authorization"),
    [
        ({"client_secret": LINKING_SECRET}, None),
        ({"client_secret": ""}, None),
        ({}, "Basic bWFkZS11cDptYWRlLXVw"),
        ({}, "Bearer made-up"),
        ({}, ""),
    ],
)
def test_a_replay_with_a_secret_stays_refused(
    assistant: PartnerApplication,
    settings: Any,
    extra: dict[str, Any],
    authorization: str | None,
) -> None:
    """It would be refused for the secret, end nothing, and so go through
    every time."""
    used, _ = _family(assistant)
    _fill_the_address(assistant, settings)

    answer = post(
        assistant,
        grant_type="refresh_token",
        refresh_token=used,
        authorization=authorization,
        **extra,
    )

    assert answer.status_code == 429
    assert live_tokens(assistant) == 2


def test_another_clients_used_token_stays_refused(
    assistant: PartnerApplication, settings: Any
) -> None:
    other = assistant_application()
    used, _ = _family(other)
    platform = linking_application()
    _fill_the_address(assistant, settings)

    assert refresh(assistant, used).status_code == 429
    assert refresh(platform, used).status_code == 429
    assert live_tokens(other) == 2


# A parameter with the name of something django-oauth-toolkit notes.


@pytest.mark.parametrize("value", ["x", ""])
def test_an_assistants_exchange_with_the_librarys_own_name(
    assistant: PartnerApplication, value: str
) -> None:
    code, verifier = stored_code(assistant)

    answer = exchange(assistant, code, verifier, refresh_token_instance=value)

    assert answer.status_code == 200, answer.content
    renewed = refresh(
        assistant, answer.json()["refresh_token"], refresh_token_instance=value
    )
    assert renewed.status_code == 200, renewed.content


def test_a_platforms_exchange_with_the_librarys_own_name() -> None:
    platform = linking_application()
    code, verifier = stored_code(platform, scope="profile:read")

    answer = Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
            "refresh_token_instance": "x",
        },
        headers={"Authorization": basic_auth(platform.client_id)},
    )

    assert answer.status_code == 200, answer.content


# A scope of only spaces.


@pytest.mark.parametrize("scope", ["", " ", "   "])
def test_a_blank_scope_counts_as_left_out(
    assistant: PartnerApplication, scope: str
) -> None:
    code, verifier = stored_code(assistant)

    issued = exchange(assistant, code, verifier, scope=scope)
    assert issued.status_code == 200, issued.content
    renewed = refresh(assistant, issued.json()["refresh_token"], scope=scope)

    assert renewed.status_code == 200, renewed.content
    assert renewed.json()["scope"] == "players:read"
    assert AccessToken.objects.get().scope == "players:read"


# The charset of a multipart body.


@pytest.mark.parametrize(
    ("charset", "value"),
    [
        ("utf-7", b"+2AA-"),
        ("unicode-escape", b"\\ud800"),
        ("idna", b"made-up"),
        ("rot13", b"made-up"),
    ],
)
@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_a_multipart_body_is_read_as_utf_8(
    assistant: PartnerApplication, url: str, charset: str, value: bytes
) -> None:
    fields = {
        b"grant_type": b"refresh_token",
        b"client_id": assistant.client_id.encode(),
        b"refresh_token": value,
        b"token": value,
    }
    parts = [
        b'--X\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % field
        for field in fields.items()
    ]

    answer = Client(raise_request_exception=False).generic(
        "POST",
        url,
        b"".join([*parts, b"--X--\r\n"]),
        content_type=f"multipart/form-data; boundary=X; charset={charset}",
    )

    # The form was read: the revoke endpoint answers 200 for any token.
    assert answer.status_code == (400 if url == TOKEN_URL else 200), answer.content


# A refused destination of a client ID metadata document.


@pytest.mark.parametrize("address", ["https://10.0.0.1/a", "https://127.0.0.1/a"])
def test_a_refused_destination_counts_once(counter_store: Any, address: str) -> None:
    application = assistant_application(approved=False)

    with pytest.raises(ApprovalRefused):
        read_client_document(
            application, actor=reviewer(), address=address, reason=REASON
        )

    assert counter_store.refusals() == {"outbound:address": 1}


# Removing a linked assistant whose client id is a web address.


@pytest.mark.parametrize("encoded", [True, False])
def test_a_player_removes_an_assistant_by_its_address(encoded: bool) -> None:
    application = assistant_application(
        client_id=ADDRESS, redirect_uris=f"{RETURN_ADDRESS} {LINKING_REDIRECT_URI}"
    )
    account = PlayerFactory.create().account
    stored_tokens(application, account=account)
    browser = signed_in(account)
    listed = browser.get("/api/v1/me/linked-apps").json()
    assert [app["application"] for app in listed] == [ADDRESS]
    sent = quote(ADDRESS, safe="") if encoded else ADDRESS

    answer = browser.delete(
        f"/api/v1/me/linked-apps/{sent}", headers=csrf_header(browser)
    )

    assert answer.status_code == 204, answer.content
    assert live_tokens(application) == 0
    assert browser.get("/api/v1/me/linked-apps").json() == []


def test_an_unknown_address_is_the_same_404() -> None:
    linked = linking_application()
    account = PlayerFactory.create().account
    player_tokens(linked, account)
    browser = signed_in(account)

    answers = [
        browser.delete(f"/api/v1/me/linked-apps/{sent}", headers=csrf_header(browser))
        for sent in (
            "made-up-unknown-client",
            ADDRESS,
            quote(ADDRESS, safe=""),
            f"{linked.client_id}/",
            f"{linked.client_id}/a",
        )
    ]

    assert {(answer.status_code, answer.content) for answer in answers} == {
        (404, answers[0].content)
    }
    assert answers[0].json()["code"] == "not_found"
    assert live_tokens(linked) == 2


# Rejecting an assistant whose client id is a web address.


def _from_document() -> PartnerApplication:
    return assistant_application(
        approved=False,
        organizer=verified_organizer(),
        client_id=ADDRESS,
        redirect_uris=RETURN_ADDRESS,
    )


def _rejections(application: PartnerApplication) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=AuditAction.OAUTH_APP_REJECT,
        ).order_by("pk")
    )


def test_a_rejected_assistant_gives_its_address_back(
    client_document_host: FakeDocumentHost,
) -> None:
    application = _from_document()

    reject_application(application, actor=reviewer(), reason=REASON)

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert not stored.client_id.startswith("https://")
    assert len(stored.client_id) == 40
    # The caller's instance too.
    assert application.client_id == stored.client_id
    assert (stored.is_assistant, stored.redirect_uris) == (True, RETURN_ADDRESS)
    (event,) = _rejections(application)
    assert (event.before or {})["client_id"] == ADDRESS
    assert (event.after or {})["client_id"] == stored.client_id

    # Its owner asks again, and a moderator reads the document again.
    owner = application.user
    assert owner is not None
    assert request_production_access(
        actor=owner, client_id=stored.client_id, requested_scope_set=None
    )
    client_document_host.publish()
    assert read_client_document(
        application, actor=reviewer(), address=ADDRESS, reason=REASON
    )


def test_a_pending_first_approval_changes_nothing_of_that() -> None:
    application = assistant_application(
        approved=False, client_id=ADDRESS, redirect_uris=RETURN_ADDRESS
    )
    approve_application(application, actor=reviewer(), scope_set="", reason=REASON)

    reject_application(application, actor=reviewer(), reason=REASON)

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert not stored.client_id.startswith("https://")
    assert stored.first_approved_at is None


def test_any_other_client_id_is_kept() -> None:
    application = assistant_application(approved=False)
    old = application.client_id

    reject_application(application, actor=reviewer(), reason=REASON)

    assert PartnerApplication.objects.get(pk=application.pk).client_id == old
    (event,) = _rejections(application)
    assert "client_id" not in {**(event.before or {}), **(event.after or {})}


def test_a_revoked_or_approved_one_keeps_its_address() -> None:
    application = _from_document()
    revoke_application(application, actor=reviewer(), reason=REASON)
    with pytest.raises(ApprovalRefused):
        reject_application(application, actor=reviewer(), reason=REASON)
    assert PartnerApplication.objects.get(pk=application.pk).client_id == ADDRESS

    approved = assistant_application(client_id=f"{ADDRESS}/2")
    PartnerApplication.objects.filter(pk=approved.pk).update(
        production_requested_at=approved.approved_at
    )
    reject_application(approved, actor=reviewer(), reason=REASON)
    assert PartnerApplication.objects.get(pk=approved.pk).client_id == f"{ADDRESS}/2"
