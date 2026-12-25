"""Suspension and revocation take effect at once (issue #29).

A token issued by ``/oauth/token/`` reaches a partner operation (the
test-only placeholders of ``test_auth``) while the application is
approved. Once a moderator suspends or revokes it, the token gets 401,
the token endpoint refuses a new one, and ``apps.matches.permissions``
refuses the application. Unsuspending lets new tokens be issued again.
Secrets and tokens are made up.
"""

import base64
from typing import TYPE_CHECKING

import pytest
from django.test import Client
from oauth2_provider.models import get_access_token_model

from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.permissions import MatchSubmission, can_create_match
from apps.partners.approval import (
    approve_application,
    revoke_application,
    suspend_application,
    unsuspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("apps.partners.tests.test_auth"),
]

AccessToken = get_access_token_model()
SECRET = "made-up-client-secret-for-tests-only"
READ = "/partner-test/ratings-read"
REASON = "Made-up review reason."


@pytest.fixture
def application() -> PartnerApplication:
    """An Organizer-owned application, approved through the service."""
    made = reviewable_application(organizer=verified_organizer(), client_secret=SECRET)
    approve_application(
        made, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    return made


def _token_request(application: PartnerApplication) -> "Response":
    basic = base64.b64encode(f"{application.client_id}:{SECRET}".encode()).decode()
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {basic}"},
    )


def _issued(application: PartnerApplication) -> str:
    response = _token_request(application)
    assert response.status_code == 200, response.content
    raw: str = response.json()["access_token"]
    return raw


def _read(raw: str) -> "Response":
    return Client().get(READ, headers={"Authorization": f"Bearer {raw}"})


def _assert_refused_by_token_endpoint(application: PartnerApplication) -> None:
    before = AccessToken.objects.count()
    response = _token_request(application)
    assert response.status_code == 400
    assert response.json()["error"] == "unauthorized_client"
    assert AccessToken.objects.count() == before


def test_a_token_of_an_approved_application_works(
    application: PartnerApplication,
) -> None:
    assert _read(_issued(application)).status_code == 200


def test_an_unapproved_application_gets_no_token() -> None:
    _assert_refused_by_token_endpoint(reviewable_application(client_secret=SECRET))


def test_suspension_ends_an_issued_token_at_once(
    application: PartnerApplication,
) -> None:
    raw = _issued(application)

    suspend_application(application, actor=reviewer(), reason=REASON)

    response = _read(raw)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_token_still_stored_fails_while_suspended(
    application: PartnerApplication,
) -> None:
    """Even a token that survived the deletion fails: is_approved is false."""
    raw = _issued(application)
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=application.approved_at
    )

    assert AccessToken.objects.filter(application=application).exists()
    assert _read(raw).status_code == 401


def test_the_token_endpoint_refuses_a_suspended_application(
    application: PartnerApplication,
) -> None:
    suspend_application(application, actor=reviewer(), reason=REASON)

    _assert_refused_by_token_endpoint(application)


def test_unsuspension_lets_new_tokens_be_issued(
    application: PartnerApplication,
) -> None:
    old = _issued(application)
    suspend_application(application, actor=reviewer(), reason=REASON)

    unsuspend_application(application, actor=reviewer(), reason=REASON)

    assert _read(_issued(application)).status_code == 200
    # The token ended by the suspension stays ended.
    assert _read(old).status_code == 401


def test_revocation_ends_an_issued_token_and_blocks_new_ones(
    application: PartnerApplication,
) -> None:
    raw = _issued(application)

    revoke_application(application, actor=reviewer(), reason=REASON)

    assert _read(raw).status_code == 401
    _assert_refused_by_token_endpoint(application)


def _submission(application: PartnerApplication) -> MatchSubmission:
    assert application.organizer is not None
    event = EventFactory.create(organizer=application.organizer)
    players = [PlayerFactory.create(), PlayerFactory.create()]
    return MatchSubmission(
        event=event,
        club=None,
        player_ids=frozenset(player.pk for player in players),
    )


def test_match_permissions_refuse_a_suspended_application(
    application: PartnerApplication,
) -> None:
    submission = _submission(application)
    stale = PartnerApplication.objects.get(pk=application.pk)
    assert can_create_match(stale, submission)

    suspend_application(application, actor=reviewer(), reason=REASON)

    # Read from the database, not from the stale instance.
    assert not can_create_match(stale, submission)


def test_match_permissions_refuse_a_revoked_application(
    application: PartnerApplication,
) -> None:
    submission = _submission(application)
    stale = PartnerApplication.objects.get(pk=application.pk)

    revoke_application(application, actor=reviewer(), reason=REASON)

    assert not can_create_match(stale, submission)


def test_match_permissions_allow_an_unsuspended_application(
    application: PartnerApplication,
) -> None:
    submission = _submission(application)
    suspend_application(application, actor=reviewer(), reason=REASON)

    unsuspend_application(application, actor=reviewer(), reason=REASON)

    assert can_create_match(application, submission)
