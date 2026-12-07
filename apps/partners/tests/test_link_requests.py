"""The pending Log in with OPEN request store (issue #75).

The authorize step stores a ``LinkRequest`` under an opaque handle, kept
only as its SHA-256, for ``OAUTH_LINK_REQUEST_SECONDS``; an Account holds
at most ``MAX_LINK_REQUESTS_PER_ACCOUNT`` live ones. The daily token
sweep deletes expired ones, and Account deletion deletes the Account's.
Made-up data only.
"""

import hashlib
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.partners import linking, tasks
from apps.partners.models import LinkRequest
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    PartnerApplicationFactory,
    linking_application,
)

pytestmark = pytest.mark.django_db

CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def _create(account: object, application: object, **kwargs: object) -> str:
    values: dict[str, object] = {
        "account": account,
        "application": application,
        "redirect_uri": LINKING_REDIRECT_URI,
        "scopes": ["profile:read"],
        "state": "made-up-state",
        "code_challenge": CHALLENGE,
    }
    values.update(kwargs)
    return linking.create_link_request(**values)  # type: ignore[arg-type]


def test_the_expiry_is_ten_minutes_and_fixed() -> None:
    assert settings.OAUTH_LINK_REQUEST_SECONDS == 600


def test_a_request_stores_only_the_handle_hash() -> None:
    account = UserFactory.create()
    application = linking_application()
    before = timezone.now()

    handle = _create(account, application)

    row = LinkRequest.objects.get()
    assert len(handle) == 43
    assert row.handle_hash == hashlib.sha256(handle.encode()).hexdigest()
    assert handle not in row.handle_hash
    assert row.account == account
    assert row.application == application
    assert row.redirect_uri == LINKING_REDIRECT_URI
    assert row.scope == "profile:read"
    assert row.state == "made-up-state"
    assert row.code_challenge == CHALLENGE
    assert row.code_challenge_method == "S256"
    expected = before + timedelta(seconds=600)
    assert abs((row.expires_at - expected).total_seconds()) < 5


def test_str_names_the_row_only() -> None:
    _create(UserFactory.create(), linking_application())
    row = LinkRequest.objects.get()

    assert str(row) == f"Link request {row.pk}"


def test_each_handle_is_new() -> None:
    account = UserFactory.create()
    application = linking_application()

    assert _create(account, application) != _create(account, application)


def test_live_finds_the_accounts_own_unexpired_request() -> None:
    account = UserFactory.create()
    handle = _create(account, linking_application())

    found = linking.live_link_request(account, handle)

    assert found is not None
    assert linking.live_link_request(UserFactory.create(), handle) is None
    changed = handle[:-1] + ("B" if handle[-1] == "A" else "A")
    assert linking.live_link_request(account, changed) is None


def test_live_never_finds_an_expired_request() -> None:
    account = UserFactory.create()
    handle = _create(account, linking_application())
    LinkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    assert linking.live_link_request(account, handle) is None


@pytest.mark.parametrize(
    "handle",
    ["", "short", "x" * 44, "a" * 42 + "!", "a" * 42 + "/", "a" * 42 + "="],
)
def test_a_malformed_handle_is_never_looked_up(handle: str) -> None:
    assert not linking.is_handle(handle)
    assert linking.live_link_request(UserFactory.create(), handle) is None


def test_an_account_holds_at_most_ten_live_requests() -> None:
    account = UserFactory.create()
    application = linking_application()
    handles = [_create(account, application) for _ in range(12)]

    assert LinkRequest.objects.filter(account=account).count() == 10
    assert linking.live_link_request(account, handles[0]) is None
    assert linking.live_link_request(account, handles[1]) is None
    assert linking.live_link_request(account, handles[-1]) is not None


def test_another_accounts_requests_do_not_count() -> None:
    application = linking_application()
    other = UserFactory.create()
    for _ in range(10):
        _create(other, application)

    _create(UserFactory.create(), application)

    assert LinkRequest.objects.filter(account=other).count() == 10


def test_creating_one_deletes_the_accounts_expired_requests() -> None:
    account = UserFactory.create()
    application = linking_application()
    _create(account, application)
    LinkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    _create(account, application)

    assert LinkRequest.objects.filter(account=account).count() == 1


def test_the_database_refuses_another_method() -> None:
    _create(UserFactory.create(), linking_application())

    with pytest.raises(IntegrityError), transaction.atomic():
        LinkRequest.objects.update(code_challenge_method="plain")


def test_the_sweep_deletes_only_expired_requests() -> None:
    account = UserFactory.create()
    application = linking_application()
    live = _create(account, application)
    _create(UserFactory.create(), application)
    LinkRequest.objects.exclude(
        handle_hash=hashlib.sha256(live.encode()).hexdigest()
    ).update(expires_at=timezone.now() - timedelta(seconds=1))

    tasks.clear_expired_tokens()

    assert LinkRequest.objects.count() == 1
    assert linking.live_link_request(account, live) is not None


def test_account_deletion_deletes_its_requests() -> None:
    account = UserFactory.create()
    other = UserFactory.create()
    application = linking_application()
    _create(account, application)
    _create(other, application)

    delete_account(account, actor=account)

    assert not LinkRequest.objects.filter(account_id=account.pk).exists()
    assert LinkRequest.objects.filter(account=other).count() == 1


def test_a_kept_account_loses_its_requests() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    _create(account, linking_application())

    result = delete_account(account, actor=account)

    assert result.account_kept is True
    assert not LinkRequest.objects.filter(account=account).exists()
