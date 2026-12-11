"""Direct authority, read from the database (issue #554, ADR 0128).

``has_direct_authority`` is true only for an application that may act now
(approved, not suspended or revoked, the sandbox rule) with a completed
direct submission approval and a stored Scope Set that holds
``matches:write``. ``can_create_match`` calls it for a match with no
Event (#555). Made-up data only.
"""

import secrets
from datetime import date, timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.matches.models import Match, MatchFormat
from apps.matches.permissions import (
    MatchPermissionDenied,
    has_direct_authority,
)
from apps.matches.services import record_match
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
MATCHES = "/api/v1/partner/matches"
PLAYED_ON = date(2026, 6, 1)


def _write(application: PartnerApplication, **values: Any) -> PartnerApplication:
    for name, value in values.items():
        setattr(application, name, value)
    application.save(update_fields=list(values))
    return application


def _direct(application: PartnerApplication) -> PartnerApplication:
    """Give a saved, approved application a completed direct submission
    approval, through update_fields as the approval service writes it. A
    test-only shortcut: no actor check, no rules, no Audit Event."""
    return _write(
        application,
        direct_approved_at=timezone.now(),
        direct_approved_by=UserFactory.create(),
    )


@pytest.fixture
def direct() -> PartnerApplication:
    return _direct(approved_application(ScopeSet.SUBMITTER))


# The predicate.


def test_an_approved_submitter_with_direct_approval_has_direct_authority(
    direct: PartnerApplication,
) -> None:
    assert has_direct_authority(direct) is True


def test_an_organizer_owned_application_may_have_it() -> None:
    application = _direct(approved_application(organizer=verified_organizer()))

    assert has_direct_authority(application) is True


def test_it_is_read_from_the_database_not_the_instance(
    direct: PartnerApplication,
) -> None:
    stale = PartnerApplication.objects.get(pk=direct.pk)
    _write(direct, direct_approved_at=None, direct_approved_by=None)

    assert stale.direct_approved_at is not None
    assert has_direct_authority(stale) is False


def test_an_instance_alone_grants_nothing() -> None:
    application = approved_application(ScopeSet.SUBMITTER)
    application.direct_approved_at = timezone.now()

    assert has_direct_authority(application) is False


def test_no_direct_approval_is_no_authority() -> None:
    assert has_direct_authority(approved_application(ScopeSet.SUBMITTER)) is False


def test_a_pending_first_approval_is_no_authority() -> None:
    application = _write(
        approved_application(ScopeSet.SUBMITTER),
        direct_first_approved_at=timezone.now(),
        direct_first_approved_by=UserFactory.create(),
    )

    assert has_direct_authority(application) is False


def test_a_read_only_scope_set_is_no_authority(direct: PartnerApplication) -> None:
    _write(direct, scope_set=ScopeSet.READ_ONLY)

    assert direct.direct_approved_at is not None
    assert has_direct_authority(direct) is False


def test_an_unapproved_application_has_none() -> None:
    application = PartnerApplicationFactory.create()

    assert has_direct_authority(application) is False


def test_a_suspended_application_has_none(direct: PartnerApplication) -> None:
    _write(direct, suspended_at=timezone.now())

    assert has_direct_authority(direct) is False


def test_a_revoked_application_has_none(direct: PartnerApplication) -> None:
    _write(
        direct,
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
    )

    assert direct.direct_approved_at is not None
    assert has_direct_authority(direct) is False


def test_a_sandbox_row_has_none_outside_a_sandbox(
    direct: PartnerApplication, settings: Any
) -> None:
    _write(direct, is_sandbox=True)

    settings.OPEN_SANDBOX = False
    assert has_direct_authority(direct) is False

    settings.OPEN_SANDBOX = True
    assert has_direct_authority(direct) is True


@pytest.mark.parametrize(
    "actor",
    [
        None,
        "not-an-actor",
        pytest.param("account", id="account"),
        pytest.param("unsaved", id="unsaved-application"),
    ],
)
def test_anything_else_has_none(actor: Any) -> None:
    if actor == "account":
        actor = UserFactory.create()
    elif actor == "unsaved":
        actor = PartnerApplication(name="Made-up App")

    assert has_direct_authority(actor) is False


# Without direct authority an application still needs an Event. With it,
# a match with no Event passes the permission check (#555); the service
# tests in test_direct_matches.py cover what happens next.


def _submission(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "team_a": [PlayerFactory.create()],
        "team_b": [PlayerFactory.create()],
        "games": ((11, 7),),
        "played_on": PLAYED_ON,
    }
    values.update(overrides)
    return values


def test_record_match_refuses_an_application_with_no_event_without_it() -> None:
    application = approved_application(ScopeSet.SUBMITTER)
    assert has_direct_authority(application) is False

    with pytest.raises(MatchPermissionDenied):
        record_match(submitted_by_application=application, **_submission())

    assert not Match.objects.exists()


def _token(application: PartnerApplication) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


@pytest.mark.parametrize("with_direct", [False, True])
def test_the_partner_api_with_no_event_needs_direct_authority(
    with_direct: bool,
) -> None:
    application = approved_application(ScopeSet.SUBMITTER)
    if with_direct:
        _direct(application)
    players = [PlayerFactory.create(), PlayerFactory.create()]
    body = {
        "external_id": "made-up-direct-no-event",
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": 7}],
    }

    response = Client().post(
        MATCHES,
        body,
        content_type="application/json",
        headers={"Authorization": f"Bearer {_token(application)}"},
    )

    # Without direct authority, 403 before anything else is read (#555).
    # With it, the match still needs a match type.
    if with_direct:
        assert response.status_code == 422
        fields = [item["field"] for item in response.json()["errors"]]
        assert fields == ["body.match_type"]
    else:
        assert response.status_code == 403
        assert response.json()["code"] == "forbidden"
    assert not Match.objects.exists()
