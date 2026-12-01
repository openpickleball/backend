"""The API holds an Account until it accepts new agreement versions
(issue #237, ADR 0082).

After a version bump in settings, an Account that accepted only the old
version gets 403 ``agreements_required`` on every first-party operation,
on both clients, until it accepts the new version. Only the agreement
that changed is asked for. A few operations stay open while held.
Made-up data only.
"""

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.models import EmailAddress
from django.db import connection
from django.http import HttpRequest
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from ninja.operation import Operation

from apps.accounts.agreements import AccountGone, accept_pending, current_versions
from apps.accounts.forms import ACCEPT_PRIVACY, ACCEPT_TERMS
from apps.accounts.models import Agreement, AgreementAcceptance
from apps.accounts.tests.agreements import UNHELD_OPERATIONS
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    HeadlessSession,
    browser_client,
    csrf_header,
)
from apps.partners.auth import PartnerAuth
from apps.partners.scopes import Scope
from config.api import OpenNinjaAPI, _held_operation_ids, api
from config.auth import (
    AGREEMENTS_REQUIRED_MESSAGE,
    MFA_REQUIRED_MESSAGE,
    SessionAuth,
    SessionTokenAuth,
    account_auth,
    account_auth_unheld,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

ME = "/api/v1/accounts/me"
AGREEMENTS = "/api/v1/accounts/me/agreements"
EXPORT = "/api/v1/me/export"
EXPORT_DOWNLOAD = "/api/v1/me/export/download"
# A held operation that needs nothing but a signed-in Account.
HELD = "/api/v1/me/matches/awaiting-confirmation"
PLAYER = "/api/v1/me/player"

TERMS = Agreement.TERMS_OF_SERVICE.value
PRIVACY = Agreement.PRIVACY_POLICY.value

# The only operations that skip the agreements check (ADR 0082, item 3).
EXEMPT_OPERATIONS = UNHELD_OPERATIONS

AGREEMENTS_REQUIRED = {
    "code": "agreements_required",
    "message": AGREEMENTS_REQUIRED_MESSAGE,
    "errors": [],
}


@pytest.fixture(autouse=True)
def _one_step_of_clock_drift(settings: Any) -> None:
    settings.MFA_TOTP_TOLERANCE = 1


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _verified(**fields: Any) -> "_User":
    account = UserFactory.create(password=PASSWORD, **fields)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def _signed_in(base: str, **fields: Any) -> tuple["_User", HeadlessSession]:
    account = _verified(**fields)
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    return account, session


def _headers(session: HeadlessSession) -> dict[str, str]:
    if session.base == BROWSER:
        return csrf_header(session.client)
    return {"X-Session-Token": session.token or ""}


def _get(session: HeadlessSession, path: str) -> Any:
    return session.client.get(path, headers=_headers(session))


def _post(session: HeadlessSession, path: str, data: Any = None) -> Any:
    return session.client.post(
        path,
        data if data is not None else {},
        content_type="application/json",
        headers=_headers(session),
    )


def _delete(session: HeadlessSession, path: str) -> Any:
    return session.client.delete(path, headers=_headers(session))


def _bump_privacy(settings: Any) -> int:
    settings.PRIVACY_POLICY_VERSION += 1
    return int(settings.PRIVACY_POLICY_VERSION)


def _rows(account: "_User") -> set[tuple[str, int]]:
    return set(
        AgreementAcceptance.objects.filter(account=account).values_list(
            "agreement", "version"
        )
    )


# Who is held


def test_an_account_that_accepted_the_current_versions_is_not_held(base: str) -> None:
    _, session = _signed_in(base)

    assert _get(session, HELD).status_code == 200


def test_a_privacy_policy_bump_holds_the_account(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    response = _get(session, HELD)

    assert response.status_code == 403
    assert response.json() == AGREEMENTS_REQUIRED


def test_a_terms_bump_holds_the_account(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    settings.TERMS_OF_SERVICE_VERSION += 1

    response = _get(session, HELD)

    assert response.status_code == 403
    assert response.json() == AGREEMENTS_REQUIRED


def test_an_unsafe_held_request_is_refused_too(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    response = _post(session, PLAYER, {})

    assert response.status_code == 403
    assert response.json() == AGREEMENTS_REQUIRED


def test_an_account_with_no_rows_is_held(base: str) -> None:
    _, session = _signed_in(base, agreements=False)

    assert _get(session, HELD).json() == AGREEMENTS_REQUIRED


def test_a_staff_account_is_held(base: str) -> None:
    account = _verified(is_staff=True, mfa=False, agreements=False)
    secret = enroll_totp(account).secret
    session = HeadlessSession(base)
    assert session.mfa_login(account.email, totp_code(secret)).status_code == 200

    assert _get(session, HELD).json() == AGREEMENTS_REQUIRED


def test_a_rolled_back_setting_does_not_hold(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    settings.PRIVACY_POLICY_VERSION -= 1
    settings.TERMS_OF_SERVICE_VERSION -= 1

    assert _get(session, HELD).status_code == 200


def test_a_later_version_than_the_setting_counts() -> None:
    account = UserFactory.create(agreements=False)
    versions = current_versions()
    for agreement, version in versions.items():
        AgreementAcceptance.objects.create(
            account=account,
            agreement=agreement,
            version=version + 2,
            accepted_at=timezone.now(),
        )
    client = Client()
    client.force_login(account)

    assert client.get(HELD).status_code == 200


# The order of the answers


def test_no_account_still_gets_401() -> None:
    response = Client().get(HELD)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_held_browser_session_without_csrf_gets_the_csrf_403(settings: Any) -> None:
    account = _verified()
    client = browser_client()
    client.post(
        f"{BROWSER}/auth/login",
        {"email": account.email, "password": PASSWORD},
        content_type="application/json",
        headers=csrf_header(client),
    )
    _bump_privacy(settings)

    response = client.post(PLAYER, {}, content_type="application/json")

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_mfa_required_comes_before_agreements_required(base: str) -> None:
    _, session = _signed_in(base, is_staff=True, mfa=False, agreements=False)

    response = _get(session, HELD)

    assert response.status_code == 403
    assert response.json() == {
        "code": "mfa_required",
        "message": MFA_REQUIRED_MESSAGE,
        "errors": [],
    }


@pytest.mark.parametrize("path", [ME, AGREEMENTS])
def test_an_exempt_operation_still_checks_mfa(base: str, path: str) -> None:
    _, session = _signed_in(base, is_staff=True, mfa=False, agreements=False)

    response = _get(session, path)

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"


def test_an_exempt_unsafe_operation_still_checks_csrf(settings: Any) -> None:
    account = _verified()
    client = browser_client()
    client.post(
        f"{BROWSER}/auth/login",
        {"email": account.email, "password": PASSWORD},
        content_type="application/json",
        headers=csrf_header(client),
    )
    _bump_privacy(settings)
    before = _rows(account)

    response = client.post(
        AGREEMENTS, {"accepted_privacy": True}, content_type="application/json"
    )

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert _rows(account) == before


# What keeps working while held


def test_reading_the_current_account_works_while_held(base: str, settings: Any) -> None:
    account, session = _signed_in(base)
    _bump_privacy(settings)

    response = _get(session, ME)

    assert response.status_code == 200
    assert response.json() == {"email": account.email}


def test_requesting_an_export_works_while_held(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    assert _post(session, EXPORT).json()["code"] == "reauthentication_required"
    session.reauthenticate()

    assert _post(session, EXPORT).status_code == 202


def test_downloading_an_export_works_while_held(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    response = _post(session, EXPORT_DOWNLOAD, {"key": "made-up-unknown-key"})

    # Past the hold: the operation's own answer for an unknown key.
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_deleting_the_account_works_while_held(base: str, settings: Any) -> None:
    account, session = _signed_in(base)
    _bump_privacy(settings)

    assert _delete(session, ME).json()["code"] == "reauthentication_required"
    session.reauthenticate()

    assert _delete(session, ME).status_code == 204
    assert not type(account).objects.filter(pk=account.pk, is_active=True).exists()


def test_allauth_logout_works_while_held(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    response = session.logout()

    assert response.status_code == 401
    assert response.json()["meta"]["is_authenticated"] is False


def test_allauth_session_endpoint_works_while_held(base: str, settings: Any) -> None:
    _, session = _signed_in(base)
    _bump_privacy(settings)

    assert session.get("auth/session").status_code == 200


# Reading the agreements


def test_get_agreements_lists_only_the_changed_one_as_pending(
    base: str, settings: Any
) -> None:
    _, session = _signed_in(base)
    old = settings.PRIVACY_POLICY_VERSION
    new = _bump_privacy(settings)

    response = _get(session, AGREEMENTS)

    assert response.status_code == 200
    assert response.json() == {
        "agreements": [
            {
                "agreement": TERMS,
                "current_version": settings.TERMS_OF_SERVICE_VERSION,
                "accepted_version": settings.TERMS_OF_SERVICE_VERSION,
                "pending": False,
            },
            {
                "agreement": PRIVACY,
                "current_version": new,
                "accepted_version": old,
                "pending": True,
            },
        ]
    }


def test_get_agreements_without_rows_shows_null(base: str) -> None:
    _, session = _signed_in(base, agreements=False)

    body = _get(session, AGREEMENTS).json()

    assert [item["accepted_version"] for item in body["agreements"]] == [None, None]
    assert [item["pending"] for item in body["agreements"]] == [True, True]


# Accepting


def test_accepting_the_changed_agreement_releases_the_hold(
    base: str, settings: Any
) -> None:
    account, session = _signed_in(base)
    old = settings.PRIVACY_POLICY_VERSION
    new = _bump_privacy(settings)
    before = timezone.now()

    response = _post(session, AGREEMENTS, {"accepted_privacy": True})

    assert response.status_code == 200
    assert response.json()["agreements"][1] == {
        "agreement": PRIVACY,
        "current_version": new,
        "accepted_version": new,
        "pending": False,
    }
    assert _rows(account) == {
        (TERMS, settings.TERMS_OF_SERVICE_VERSION),
        (PRIVACY, old),
        (PRIVACY, new),
    }
    row = AgreementAcceptance.objects.get(account=account, version=new)
    assert before <= row.accepted_at <= timezone.now()
    assert _get(session, HELD).status_code == 200


def test_accepting_both_after_no_rows(base: str) -> None:
    account, session = _signed_in(base, agreements=False)

    response = _post(
        session, AGREEMENTS, {"accepted_terms": True, "accepted_privacy": True}
    )

    assert response.status_code == 200
    assert _rows(account) == set(current_versions().items())
    assert _get(session, HELD).status_code == 200


def test_a_field_for_an_agreement_not_pending_is_ignored(
    base: str, settings: Any
) -> None:
    account, session = _signed_in(base)
    new = _bump_privacy(settings)

    response = _post(
        session, AGREEMENTS, {"accepted_terms": False, "accepted_privacy": True}
    )

    assert response.status_code == 200
    assert (PRIVACY, new) in _rows(account)
    assert len(_rows(account)) == 3


@pytest.mark.parametrize(
    "body",
    [{}, {"accepted_privacy": False}, {"accepted_privacy": None}],
    ids=["missing", "false", "null"],
)
def test_a_pending_agreement_not_accepted_is_422(
    base: str, settings: Any, body: dict[str, Any]
) -> None:
    account, session = _signed_in(base)
    _bump_privacy(settings)
    before = _rows(account)

    response = _post(session, AGREEMENTS, {"accepted_terms": True, **body})

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {
                "field": "body.accepted_privacy",
                "code": "required",
                "message": ACCEPT_PRIVACY,
            }
        ],
    }
    assert _rows(account) == before


def test_both_pending_and_neither_accepted_is_two_errors(base: str) -> None:
    account, session = _signed_in(base, agreements=False)

    response = _post(session, AGREEMENTS, {})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "body.accepted_terms", "code": "required", "message": ACCEPT_TERMS},
        {
            "field": "body.accepted_privacy",
            "code": "required",
            "message": ACCEPT_PRIVACY,
        },
    ]
    assert _rows(account) == set()


def test_a_string_true_is_refused(base: str, settings: Any) -> None:
    account, session = _signed_in(base)
    _bump_privacy(settings)
    before = _rows(account)

    response = _post(session, AGREEMENTS, {"accepted_privacy": "true"})

    assert response.status_code == 422
    assert [error["field"] for error in response.json()["errors"]] == [
        "body.accepted_privacy"
    ]
    assert _rows(account) == before


def test_accepting_with_nothing_pending_writes_nothing(base: str) -> None:
    account, session = _signed_in(base)
    before = _rows(account)

    response = _post(session, AGREEMENTS, {})

    assert response.status_code == 200
    assert all(not item["pending"] for item in response.json()["agreements"])
    assert _rows(account) == before


def test_a_repeated_accept_writes_nothing_more(base: str, settings: Any) -> None:
    account, session = _signed_in(base)
    _bump_privacy(settings)
    assert _post(session, AGREEMENTS, {"accepted_privacy": True}).status_code == 200
    first = AgreementAcceptance.objects.filter(account=account).count()

    response = _post(session, AGREEMENTS, {"accepted_privacy": True})

    assert response.status_code == 200
    assert AgreementAcceptance.objects.filter(account=account).count() == first


def test_accepting_locks_the_account_row(settings: Any) -> None:
    account = UserFactory.create()
    _bump_privacy(settings)
    client = Client()
    client.force_login(account)

    with CaptureQueriesContext(connection) as queries:
        response = client.post(
            AGREEMENTS, {"accepted_privacy": True}, content_type="application/json"
        )

    assert response.status_code == 200
    table = account._meta.db_table
    locks = [
        query["sql"]
        for query in queries.captured_queries
        if "FOR NO KEY UPDATE" in query["sql"] and f'FROM "{table}"' in query["sql"]
    ]
    assert locks
    # The lock comes before the acceptance rows are written.
    sqls = [query["sql"] for query in queries.captured_queries]
    insert = next(i for i, sql in enumerate(sqls) if sql.startswith("INSERT"))
    assert sqls.index(locks[0]) < insert


def test_the_hold_shares_the_mfa_query(settings: Any) -> None:
    """The agreements check reads the acceptance rows in the MFA check's
    query (ADR 0082), so a held operation costs no extra query."""
    account = UserFactory.create()
    client = Client()
    client.force_login(account)

    with CaptureQueriesContext(connection) as queries:
        assert client.get(HELD).status_code == 200

    reads = [
        query["sql"]
        for query in queries.captured_queries
        if "accounts_agreementacceptance" in query["sql"]
    ]
    assert len(reads) == 1
    assert "mfa_authenticator" in reads[0]


# Which operations are exempt


def _operations(target: OpenNinjaAPI = api) -> dict[str, Operation]:
    return {
        str(operation.operation_id): operation
        for bound_router in target._get_bound_routers()
        for path_view in bound_router.path_operations.values()
        for operation in path_view.operations
    }


def _account_auths(operation: Operation) -> list[SessionTokenAuth | SessionAuth]:
    return [
        auth
        for auth in operation.auth_callbacks
        if isinstance(auth, SessionTokenAuth | SessionAuth)
    ]


def _skipping(target: OpenNinjaAPI) -> set[str]:
    """The operations of ``target`` with any Account auth that skips the
    hold."""
    return {
        operation_id
        for operation_id, operation in _operations(target).items()
        if any(not auth.hold_for_agreements for auth in _account_auths(operation))
    }


def _ok(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


def _throwaway() -> OpenNinjaAPI:
    target = OpenNinjaAPI(urls_namespace=f"test-hold-{uuid.uuid4().hex}")
    target.get("/held", auth=account_auth, operation_id="held")(_ok)
    target.get(
        "/fresh",
        auth=[
            SessionTokenAuth(hold_for_agreements=False),
            SessionAuth(hold_for_agreements=False),
        ],
        operation_id="fresh",
    )(_ok)
    target.get(
        "/with_partner",
        auth=[*account_auth_unheld, PartnerAuth(scopes=[Scope.RATINGS_READ])],
        operation_id="with_partner",
    )(_ok)
    target.get(
        "/mixed",
        auth=[SessionTokenAuth(), SessionAuth(hold_for_agreements=False)],
        operation_id="mixed",
    )(_ok)
    return target


def test_the_walk_finds_exemptions_built_any_way() -> None:
    assert _skipping(_throwaway()) == {"fresh", "with_partner", "mixed"}


def test_the_document_calls_held_only_an_operation_that_holds_in_every_auth() -> None:
    assert _held_operation_ids(_throwaway()) == {"held"}


def test_only_the_listed_operations_skip_the_hold() -> None:
    """Read from each auth instance, not the list's identity, so an
    exemption built from fresh instances or a list with other methods is
    still found."""
    operations = _operations()

    assert _skipping(api) == EXEMPT_OPERATIONS
    for operation_id in EXEMPT_OPERATIONS:
        auths = _account_auths(operations[operation_id])
        assert auths, operation_id
        assert not any(auth.hold_for_agreements for auth in auths), operation_id


def test_the_exempt_operations_use_the_shared_unheld_list() -> None:
    operations = _operations()

    for operation_id in EXEMPT_OPERATIONS:
        assert operations[operation_id].auth_callbacks == account_auth_unheld


def test_the_exempt_variant_keeps_the_scheme_names() -> None:
    assert [type(auth).__name__ for auth in account_auth_unheld] == [
        type(auth).__name__ for auth in account_auth
    ]
    assert account_auth_unheld != account_auth


def test_the_document_names_agreements_required_only_on_held_operations() -> None:
    document = Client().get("/api/v1/openapi.json").json()
    operations = {
        operation["operationId"]: operation
        for path_item in document["paths"].values()
        for operation in path_item.values()
        if operation.get("security")
    }

    for operation_id, operation in operations.items():
        description = operation["responses"]["403"]["description"]
        partner_only = all(
            name not in {"SessionTokenAuth", "SessionAuth"}
            for requirement in operation["security"]
            for name in requirement
        )
        # A partner operation takes no Account (ADR 0067), so its 403 is
        # insufficient_scope, never mfa_required.
        expected = "insufficient_scope" if partner_only else "mfa_required"
        assert expected in description, operation_id
        if operation_id in EXEMPT_OPERATIONS or partner_only:
            assert "agreements_required" not in description, operation_id
        else:
            assert "agreements_required" in description, operation_id
    assert "get_agreements" in operations
    assert "accept_agreements" in operations


def test_an_old_session_is_held_from_its_next_request(settings: Any) -> None:
    """A session made before the bump is held on its next request, with
    no new sign-in (ADR 0082, option B)."""
    account = UserFactory.create()
    client = Client()
    client.force_login(account)
    assert client.get(HELD).status_code == 200
    AgreementAcceptance.objects.filter(account=account).update(
        accepted_at=timezone.now() - timedelta(days=30)
    )
    _bump_privacy(settings)

    assert client.get(HELD).json() == AGREEMENTS_REQUIRED


def test_accepting_for_an_account_no_longer_active_writes_nothing() -> None:
    """Deleted while the request ran: the lock reads the inactive row."""
    account = UserFactory.create(agreements=False)
    type(account).objects.filter(pk=account.pk).update(is_active=False)

    with pytest.raises(AccountGone):
        accept_pending(account, {TERMS: True, PRIVACY: True})

    assert _rows(account) == set()
