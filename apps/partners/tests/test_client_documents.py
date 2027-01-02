"""Client ID metadata documents that a moderator reads (issue #943, ADR
0159).

A document is read once, only when a moderator asks, and only from the one
address given. Everything in it is checked before anything is stored, and
no refusal repeats a value from it. The address becomes the client id of an
ordinary assistant, and the return addresses are never written under a
review that relies on them. Made-up data only.
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
    ResponseTooLarge,
)
from apps.partners import approval, client_documents
from apps.partners.approval import (
    ApprovalRefused,
    NotAllowedToReview,
    approve_application,
    approve_linking,
    read_client_document,
    reject_application,
    review_version,
    revoke_application,
    set_assistant,
    withdraw_linking,
)
from apps.partners.client_documents import (
    DocumentRefused,
    address_problem,
    is_document_address,
    read_document,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import live_tokens, stored_tokens
from apps.partners.tests.client_document_host import (
    ADDRESS,
    RETURN_ADDRESS,
    FakeDocumentHost,
    document,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    PartnerApplicationFactory,
    assistant_application,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

REASON = "Made-up review reason."
OTHER_ADDRESS = "https://other.example.com/client.json"
OTHER_RETURN = "https://assistant.example.com/oauth/other"
MARKER = "zqxj-marker"
# Kept before the fixture replaces it.
REAL_GET = client_documents._get


# The address.


@pytest.mark.parametrize(
    "address",
    [
        ADDRESS,
        "https://assistant.example.com/a",
        "https://assistant.example.com/a/",
        "https://assistant.example.com/.well-known/client",
        "https://assistant.example.com:443/a",
        "https://assistant.example.com/%7Ea",
        "https://assistant.example.com/" + "a" * 225,
    ],
)
def test_an_exact_https_address_is_taken(address: str) -> None:
    assert address_problem(address) is None
    assert is_document_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "made-up-client-id",
        "http://assistant.example.com/a",
        "HTTPS://assistant.example.com/a",
        "https://Assistant.example.com/a",
        "https://assistant.example.com",
        "https://assistant.example.com/",
        "https:///a",
        "https://assistant.example.com:8443/a",
        "https://assistant.example.com/a?b=c",
        "https://assistant.example.com/a?",
        "https://assistant.example.com/a#b",
        "https://assistant.example.com/a#",
        "https://user@assistant.example.com/a",
        "https://user:word@assistant.example.com/a",
        "https://assistant.example.com/a/../b",
        "https://assistant.example.com/./a",
        "https://assistant.example.com/a/%2e%2E/b",
        "https://assistant.example.com/a/.%2e",
        "https://assistant.example.com/a%2F..%2fb",
        "https://assistant.example.com/a b",
        " https://assistant.example.com/a",
        "https://assistant.example.com/a\n",
        "https://assistant.example.com/a\x00",
        "https://assistant.example.com/\u00e9",
        "https://assist\u00e1nt.example.com/a",
        "https://assistant.example.com\\@b/a",
        "https://127.0.0.1/a",
        "https://10.0.0.1/a",
        "https://0x7f.1/a",
        "https://[::1]/a",
        "https://assistant.example.com/%zz",
        "https://assistant.example.com/" + "a" * 226,
    ],
)
def test_any_other_address_is_refused_with_fixed_text(address: str) -> None:
    assert address_problem(address) == client_documents.ADDRESS_MESSAGE


# The document.


def test_a_good_document_gives_its_return_addresses(
    client_document_host: FakeDocumentHost,
) -> None:
    client_document_host.publish(
        document(redirect_uris=[RETURN_ADDRESS, OTHER_RETURN, RETURN_ADDRESS])
    )

    assert read_document(ADDRESS) == (RETURN_ADDRESS, OTHER_RETURN)
    assert client_document_host.asked == [ADDRESS]


def test_a_bad_address_is_never_asked(client_document_host: FakeDocumentHost) -> None:
    with pytest.raises(DocumentRefused):
        read_document("http://assistant.example.com/a")

    assert client_document_host.asked == []


@pytest.mark.parametrize(
    "error",
    [
        DestinationRefused(RefusalReason.ADDRESS),
        OutboundRequestFailed(FailureReason.TIMEOUT),
        ResponseTooLarge(),
        ValueError(MARKER),
    ],
)
def test_a_request_that_fails_is_refused(
    client_document_host: FakeDocumentHost, error: Exception
) -> None:
    client_document_host.fail(error)

    with pytest.raises(DocumentRefused) as refused:
        read_document(ADDRESS)

    assert str(refused.value) == client_documents.NOT_READ


@pytest.mark.parametrize("status", [201, 204, 301, 302, 307, 308, 404, 500])
def test_only_a_200_is_read(
    client_document_host: FakeDocumentHost, status: int
) -> None:
    """A redirect is never followed."""
    client_document_host.publish(status=status)

    with pytest.raises(DocumentRefused, match="status"):
        read_document(ADDRESS)
    assert client_document_host.asked == [ADDRESS]


def _padded(length: int) -> bytes:
    fields = document(client_name="")
    size = len(json.dumps(fields))
    return json.dumps({**fields, "client_name": "a" * (length - size)}).encode()


def test_the_size_limit(client_document_host: FakeDocumentHost) -> None:
    client_document_host.publish(body=_padded(16 * 1024))
    assert read_document(ADDRESS) == (RETURN_ADDRESS,)

    client_document_host.publish(body=_padded(16 * 1024 + 1))
    with pytest.raises(DocumentRefused, match="large"):
        read_document(ADDRESS)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html></html>",
        b"\xff\xfe\x00",
        b"[" * 16_000,
        b'{"a":' * 3_000,
        b"[]",
        b"null",
        b'"made-up"',
        b"1" * 5_000,
    ],
)
def test_a_body_that_is_no_json_object_is_refused(
    client_document_host: FakeDocumentHost, body: bytes
) -> None:
    client_document_host.publish(body=body)

    with pytest.raises(DocumentRefused) as refused:
        read_document(ADDRESS)

    assert str(refused.value) == client_documents.NOT_AN_OBJECT


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"client_id": None}, client_documents.OTHER_CLIENT_ID),
        ({"client_id": f"{ADDRESS}/"}, client_documents.OTHER_CLIENT_ID),
        ({"client_id": ADDRESS.upper()}, client_documents.OTHER_CLIENT_ID),
        ({"client_id": [ADDRESS]}, client_documents.OTHER_CLIENT_ID),
        ({"token_endpoint_auth_method": None}, client_documents.NOT_PUBLIC),
        (
            {"token_endpoint_auth_method": "client_secret_basic"},
            client_documents.NOT_PUBLIC,
        ),
        ({"token_endpoint_auth_method": ["none"]}, client_documents.NOT_PUBLIC),
        ({"client_secret": MARKER}, client_documents.NOT_PUBLIC),
        ({"client_secret": ""}, client_documents.NOT_PUBLIC),
        ({"redirect_uris": None}, client_documents.RETURN_ADDRESSES),
        ({"redirect_uris": []}, client_documents.RETURN_ADDRESSES),
        ({"redirect_uris": RETURN_ADDRESS}, client_documents.RETURN_ADDRESSES),
        ({"redirect_uris": {"a": "b"}}, client_documents.RETURN_ADDRESSES),
        ({"redirect_uris": [RETURN_ADDRESS, 1]}, client_documents.RETURN_ADDRESSES),
        (
            {"redirect_uris": [f"{RETURN_ADDRESS}/{n}" for n in range(11)]},
            client_documents.RETURN_ADDRESSES,
        ),
    ],
)
def test_a_document_that_breaks_a_rule_is_refused(
    client_document_host: FakeDocumentHost, changes: dict[str, Any], message: str
) -> None:
    client_document_host.publish(document(**changes))

    with pytest.raises(DocumentRefused) as refused:
        read_document(ADDRESS)

    assert str(refused.value) == message


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "http://127.0.0.1/callback",
        "http://localhost:1234/callback",
        "http://assistant.example.com/callback",
        "HTTPS://assistant.example.com/callback",
        "madeup:/callback",
        "https:///callback",
        "https://assistant.example.com/a b",
        "https://assistant.example.com/a\thttps://evil.example.com/",
        "https://assistant.example.com/a\nhttps://evil.example.com/",
        "https://assistant.example.com/a\u00a0b",
        "https://assistant.example.com/a#b",
        "https://assistant.example.com/a#",
        "https://user@assistant.example.com/a",
        "https://assistant.example.com\\@evil.example.com/a",
        "https://assistant.example.com:nope/a",
        "https://assistant.example.com:99999/a",
        "https://[/a",
        "https://\u00e9.example.com/a",
        "https://assistant.example.com/a\x00",
    ],
)
def test_one_bad_return_address_refuses_the_whole_document(
    client_document_host: FakeDocumentHost, bad: str
) -> None:
    client_document_host.publish(document(redirect_uris=[RETURN_ADDRESS, bad]))

    with pytest.raises(DocumentRefused) as refused:
        read_document(ADDRESS)

    assert str(refused.value) == client_documents.RETURN_ADDRESSES


def test_the_document_is_read_with_the_outbound_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    def request(method: str, url: str, **kwargs: Any) -> OutboundResponse:
        sent.append((method, url, kwargs))
        return OutboundResponse(
            status=200,
            headers=ResponseHeaders({}),
            body=json.dumps(document()).encode(),
        )

    monkeypatch.setattr(client_documents, "_get", REAL_GET)
    monkeypatch.setattr(client_documents, "request", request)

    assert read_document(ADDRESS) == (RETURN_ADDRESS,)
    assert sent == [("GET", ADDRESS, {"headers": {"Accept": "application/json"}})]


# The service.


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


def _assistant(**kwargs: Any) -> PartnerApplication:
    return assistant_application(
        approved=False, organizer=verified_organizer(), **kwargs
    )


def _from_document(**kwargs: Any) -> PartnerApplication:
    """An unapproved assistant whose client id is ``ADDRESS``."""
    return _assistant(client_id=ADDRESS, redirect_uris=RETURN_ADDRESS, **kwargs)


def _read(
    application: PartnerApplication, actor: "_User", address: str = ADDRESS
) -> bool:
    return read_client_document(
        application, actor=actor, address=address, reason=REASON
    )


def _stored(application: PartnerApplication) -> tuple[str, str]:
    row = PartnerApplication.objects.get(pk=application.pk)
    return row.client_id, row.redirect_uris


def _events(application: PartnerApplication) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=AuditAction.OAUTH_APP_CLIENT_DOCUMENT,
        ).order_by("pk")
    )


def _refuses(
    application: PartnerApplication, actor: "_User", message: str, address: str
) -> None:
    before = PartnerApplication.objects.filter(pk=application.pk).values().get()
    with pytest.raises(ApprovalRefused) as refused:
        _read(application, actor, address)
    assert str(refused.value) == message
    after = PartnerApplication.objects.filter(pk=application.pk).values().get()
    assert after == before
    assert _events(application) == []


@pytest.mark.django_db
def test_the_address_becomes_the_client_id(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    application = _assistant()
    old = application.client_id
    version = review_version(application)
    client_document_host.publish(document(redirect_uris=[RETURN_ADDRESS, OTHER_RETURN]))

    assert _read(application, moderator, f" {ADDRESS} ") is True

    addresses = f"{RETURN_ADDRESS} {OTHER_RETURN}"
    assert _stored(application) == (ADDRESS, addresses)
    # The caller's instance too.
    assert (application.client_id, application.redirect_uris) == (ADDRESS, addresses)
    (event,) = _events(application)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.before == {
        "client_id": old,
        "redirect_uris": LINKING_REDIRECT_URI,
    }
    assert event.after == {"client_id": ADDRESS, "redirect_uris": addresses}
    # An approval page opened before it is refused.
    with pytest.raises(ApprovalRefused, match="changed after your page"):
        approve_application(
            application,
            actor=moderator,
            scope_set="",
            reason=REASON,
            reviewed=version,
        )


@pytest.mark.django_db
def test_it_is_an_ordinary_application_after(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    application = _assistant()
    source = application.registration_source
    client_document_host.publish()

    _read(application, moderator)
    stored = PartnerApplication.objects.get(pk=application.pk)

    assert stored.registration_source == source
    assert stored.cimd_expires_at is None
    assert stored.is_assistant
    assert not stored.is_approved


@pytest.mark.django_db
@pytest.mark.parametrize("address", ["", "  ", ADDRESS])
def test_an_unchanged_document_changes_and_records_nothing(
    moderator: "_User", client_document_host: FakeDocumentHost, address: str
) -> None:
    application = _from_document()
    application.redirect_uris = f"{OTHER_RETURN} {RETURN_ADDRESS}"
    application.save(update_fields=["redirect_uris"])
    client_document_host.publish(document(redirect_uris=[RETURN_ADDRESS, OTHER_RETURN]))

    assert _read(application, moderator, address) is False

    assert client_document_host.asked == [ADDRESS]
    assert _events(application) == []


@pytest.mark.django_db
def test_a_changed_document_is_written_before_any_review(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    application = _from_document()
    client_document_host.publish(document(redirect_uris=[OTHER_RETURN]))

    assert _read(application, moderator, "") is True

    assert _stored(application) == (ADDRESS, OTHER_RETURN)


@pytest.mark.django_db
def test_a_refused_document_changes_nothing(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    client_document_host.publish(document(client_secret=MARKER))
    _refuses(_assistant(), moderator, client_documents.NOT_PUBLIC, ADDRESS)
    for address in ("http://assistant.example.com/a", f"{ADDRESS}\x00", "a\x00"):
        _refuses(_assistant(), moderator, client_documents.ADDRESS_MESSAGE, address)


@pytest.mark.django_db
def test_an_assistant_with_no_address_needs_one(moderator: "_User") -> None:
    _refuses(_assistant(), moderator, approval.DOCUMENT_NO_ADDRESS, "")


# Who may, and for what. Each refusal comes before the document is asked for.


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["", " ", "a" * 1001])
def test_it_needs_a_reason(
    moderator: "_User", client_document_host: FakeDocumentHost, reason: str
) -> None:
    with pytest.raises(ValueError, match="reason"):
        read_client_document(
            _assistant(), actor=moderator, address=ADDRESS, reason=reason
        )
    assert client_document_host.asked == []


@pytest.mark.django_db
def test_only_a_moderator_not_tied_to_it_reads_one(
    client_document_host: FakeDocumentHost,
) -> None:
    client_document_host.publish()
    own = reviewer()
    application = assistant_application(approved=False, user=own)

    for actor in (UserFactory.create(mfa=True), own):
        with pytest.raises(NotAllowedToReview):
            _read(application, actor)

    assert client_document_host.asked == []


def _platform() -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer())


def _revoked() -> PartnerApplication:
    application = _from_document()
    revoke_application(application, actor=reviewer(), reason=REASON)
    return application


def _rejected() -> PartnerApplication:
    application = _assistant()
    reject_application(application, actor=reviewer(), reason=REASON)
    return application


def _first_approval() -> PartnerApplication:
    application = assistant_application(approved=False)
    approve_application(application, actor=reviewer(), scope_set="", reason=REASON)
    return application


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("make", "message"),
    [
        (_platform, "DOCUMENT_NOT_ASSISTANT"),
        (_revoked, "REVOKED"),
        (_rejected, "NO_REQUEST"),
        (_first_approval, "DOCUMENT_ADDRESS_SETTLED"),
        (lambda: assistant_application(linking=False), "DOCUMENT_ADDRESS_SETTLED"),
        (assistant_application, "DOCUMENT_ADDRESS_SETTLED"),
    ],
)
def test_the_address_is_set_only_before_an_approval(
    moderator: "_User",
    client_document_host: FakeDocumentHost,
    make: Callable[[], PartnerApplication],
    message: str,
) -> None:
    client_document_host.publish()

    _refuses(make(), moderator, getattr(approval, message), ADDRESS)

    assert client_document_host.asked == []


@pytest.mark.django_db
def test_another_applications_client_id_is_refused(
    moderator: "_User",
    client_document_host: FakeDocumentHost,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    PartnerApplicationFactory.create(client_id=ADDRESS)
    client_document_host.publish()

    _refuses(_assistant(), moderator, approval.DOCUMENT_ADDRESS_TAKEN, ADDRESS)
    assert client_document_host.asked == []

    # Stored by another after the check: the unique column decides.
    monkeypatch.setattr(approval, "_address_taken", lambda *args: False)
    _refuses(_assistant(), moderator, approval.DOCUMENT_ADDRESS_TAKEN, ADDRESS)


@pytest.mark.django_db
def test_another_integrity_error_is_not_hidden(
    moderator: "_User",
    client_document_host: FakeDocumentHost,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_document_host.publish()
    monkeypatch.setattr(
        approval,
        "record_event",
        lambda **kwargs: (_ for _ in ()).throw(IntegrityError("made up")),
    )

    with pytest.raises(IntegrityError):
        _read(_assistant(), moderator)


# A review that relies on the return addresses.


def _approve_both(application: PartnerApplication, *, linking_only: int = 2) -> None:
    for actor in (reviewer(), reviewer()):
        approve_application(application, actor=actor, scope_set="", reason=REASON)
    for actor in [reviewer() for _ in range(linking_only)]:
        approve_linking(application, actor=actor, reason=REASON)


def _platform_assistant() -> PartnerApplication:
    return assistant_application(
        approved=False, client_id=ADDRESS, redirect_uris=RETURN_ADDRESS
    )


def _with_first_production() -> PartnerApplication:
    application = _platform_assistant()
    approve_application(application, actor=reviewer(), scope_set="", reason=REASON)
    return application


def _with_first_linking() -> PartnerApplication:
    application = _platform_assistant()
    _approve_both(application, linking_only=1)
    return application


def _with_linking() -> PartnerApplication:
    application = _platform_assistant()
    _approve_both(application)
    return application


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make", [_with_first_production, _with_first_linking, _with_linking]
)
def test_a_changed_document_never_changes_a_reviewed_application(
    moderator: "_User",
    client_document_host: FakeDocumentHost,
    make: Callable[[], PartnerApplication],
) -> None:
    application = make()
    client_document_host.publish(document(redirect_uris=[RETURN_ADDRESS, OTHER_RETURN]))

    _refuses(application, moderator, approval.DOCUMENT_CHANGED, "")

    # The same one is no problem.
    client_document_host.publish()
    assert _read(application, moderator, "") is False


@pytest.mark.django_db
def test_a_completed_production_approval_lets_a_change_in(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    """It does not rely on the return addresses: Log in with OPEN does, and
    its review comes after."""
    application = _with_first_production()
    approve_application(application, actor=reviewer(), scope_set="", reason=REASON)
    client_document_host.publish(document(redirect_uris=[OTHER_RETURN]))

    assert _read(application, moderator, "") is True

    assert _stored(application) == (ADDRESS, OTHER_RETURN)


@pytest.mark.django_db
def test_a_change_goes_through_a_withdrawal_and_two_new_approvals(
    moderator: "_User", client_document_host: FakeDocumentHost
) -> None:
    application = _with_linking()
    stored_tokens(application)
    client_document_host.publish(document(redirect_uris=[OTHER_RETURN]))

    withdraw_linking(application, actor=moderator, reason=REASON)
    assert live_tokens(application) == 0
    assert _read(application, moderator, "") is True

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.redirect_uris == OTHER_RETURN
    assert stored.linking_approved_at is None
    for actor in (reviewer(), reviewer()):
        approve_linking(stored, actor=actor, reason=REASON)
    assert stored.linking_approved_at is not None


# Something that happens while the document is read.


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("meanwhile", "message"),
    [
        (
            lambda app: revoke_application(app, actor=reviewer(), reason=REASON),
            "REVOKED",
        ),
        (
            lambda app: PartnerApplication.objects.filter(pk=app.pk).update(
                production_requested_at=None
            ),
            "NO_REQUEST",
        ),
        (
            lambda app: PartnerApplication.objects.filter(pk=app.pk).update(
                client_id=OTHER_ADDRESS
            ),
            "CHANGED_SINCE_REVIEW",
        ),
        (
            lambda app: PartnerApplicationFactory.create(client_id=ADDRESS),
            "DOCUMENT_ADDRESS_TAKEN",
        ),
        (
            lambda app: set_assistant(
                app, actor=reviewer(), assistant=False, reason=REASON
            ),
            "DOCUMENT_NOT_ASSISTANT",
        ),
    ],
)
def test_the_state_is_checked_again_under_the_lock(
    moderator: "_User",
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: Callable[[PartnerApplication], object],
    message: str,
) -> None:
    application = _assistant()

    def read(address: str) -> tuple[str, ...]:
        meanwhile(PartnerApplication.objects.get(pk=application.pk))
        return (RETURN_ADDRESS,)

    monkeypatch.setattr(approval, "read_document", read)

    with pytest.raises(ApprovalRefused) as refused:
        _read(application, moderator)

    assert str(refused.value) == getattr(approval, message)
    assert _stored(application)[1] == LINKING_REDIRECT_URI
    assert _events(application) == []


@pytest.mark.django_db
def test_a_moderator_who_joined_the_organizer_meanwhile_is_refused(
    moderator: "_User", monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _assistant()

    def read(address: str) -> tuple[str, ...]:
        PartnerApplication.objects.filter(pk=application.pk).update(user=moderator)
        return (RETURN_ADDRESS,)

    monkeypatch.setattr(approval, "read_document", read)

    with pytest.raises(NotAllowedToReview):
        _read(application, moderator)

    assert _stored(application)[1] == LINKING_REDIRECT_URI


@pytest.mark.django_db
def test_an_application_with_a_document_stays_an_assistant(
    moderator: "_User",
) -> None:
    application = _from_document()

    with pytest.raises(ApprovalRefused) as refused:
        set_assistant(application, actor=moderator, assistant=False, reason=REASON)

    assert str(refused.value) == approval.ASSISTANT_HAS_DOCUMENT
    assert PartnerApplication.objects.get(pk=application.pk).is_assistant
