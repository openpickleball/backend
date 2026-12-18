"""A results-only Partner Application (#678): it sends matches and reads
them back, and nothing else. Made-up data only.

The results-only Scope Set holds ``matches:write`` and ``matches:read``,
never a rating, player, or webhook scope. Neither it nor read only holds
the other, so a move between them is never a narrowing: each way across
goes through submitter, with a review.
"""

import json

import pytest
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import has_direct_authority, in_direct_trial
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.approval import (
    NARROWER_BY_APPROVAL,
    SCOPE_SET_WIDENS,
    SCOPE_SETS_APART,
    WIDER_THAN_REQUESTED,
    ApprovalOutcome,
    ApprovalRefused,
    approve_application,
    approve_direct,
    set_scope_set,
)
from apps.partners.models import DIRECT_FIELDS, PartnerApplication
from apps.partners.registration import (
    NARROWER_REQUEST,
    InvalidScopeSet,
    request_production_access,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    approve,
    approved_application,
    open_request,
    reviewable_application,
    reviewer,
)
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.models import WebhookEndpoint
from apps.webhooks.tests.factories import URL, WebhookEndpointFactory, access_token

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
APART = [
    (ScopeSet.READ_ONLY, ScopeSet.RESULTS_ONLY),
    (ScopeSet.RESULTS_ONLY, ScopeSet.READ_ONLY),
]
NARROW = [ScopeSet.READ_ONLY, ScopeSet.RESULTS_ONLY]
OWN_SCOPES = "matches:read matches:write"


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _values(application: PartnerApplication) -> dict[str, object]:
    return {**PartnerApplication.objects.filter(pk=application.pk).values()[0]}


def _events(application: PartnerApplication) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
        ).order_by("pk")
    )


def _owned(requested: ScopeSet = ScopeSet.SUBMITTER) -> PartnerApplication:
    return reviewable_application(requested, organizer=verified_organizer())


def _holding(
    held: ScopeSet, requested: ScopeSet = ScopeSet.SUBMITTER
) -> PartnerApplication:
    """An Organizer-owned application approved with ``held``, whose owner
    has an open request for ``requested``."""
    return approve(_owned(requested), held)


def _call(
    raw: str, method: str, path: str, body: object = None
) -> tuple[int, dict[str, object]]:
    response = Client().generic(
        method,
        f"/api/v1/partner{path}",
        "" if body is None else json.dumps(body),
        content_type="application/json",
        headers={"Authorization": f"Bearer {raw}"},
    )
    return response.status_code, response.json()


# What its token reaches.


def test_it_reads_the_matches_it_submitted() -> None:
    application = direct_application()
    approve(application, ScopeSet.RESULTS_ONLY)
    match = MatchFactory.create(direct=True, submitted_by_application=application)

    status, body = _call(
        access_token(application, OWN_SCOPES), "GET", f"/matches/{match.public_code}"
    )

    assert status == 200
    assert body["code"] == match.public_code


def test_its_match_submission_passes_the_scope_check() -> None:
    raw = access_token(approved_application(ScopeSet.RESULTS_ONLY), OWN_SCOPES)

    status, _ = _call(raw, "POST", "/matches", {})

    # The empty body is refused, after the token was accepted.
    assert status == 422


def test_it_cannot_read_ratings_or_manage_webhooks() -> None:
    raw = access_token(approved_application(ScopeSet.RESULTS_ONLY), OWN_SCOPES)
    player = PlayerFactory.create()
    endpoint = {"url": URL, "events": ["match.confirmed"]}

    for method, path, body in (
        ("GET", f"/players/{player.public_code}/ratings", None),
        ("GET", f"/ratings?player={player.public_code}", None),
        ("POST", "/ratings/lookup", {"player": [player.public_code]}),
        ("GET", "/webhooks", None),
        ("POST", "/webhooks", endpoint),
    ):
        status, answer = _call(raw, method, path, body)
        assert (status, answer["code"]) == (403, "insufficient_scope"), path
    assert not WebhookEndpoint.objects.exists()


def test_narrowing_ends_the_dropped_scopes_of_an_old_token_at_once() -> None:
    application = _holding(ScopeSet.SUBMITTER)
    WebhookEndpointFactory.create(application=application)
    player = PlayerFactory.create()
    webhooks = access_token(application, "webhooks:manage")
    ratings = access_token(application, "ratings:read")
    matches = access_token(application, "matches:read")
    rating_path = f"/players/{player.public_code}/ratings"
    assert _call(webhooks, "GET", "/webhooks")[0] == 200
    assert _call(ratings, "GET", rating_path)[0] == 200

    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.RESULTS_ONLY, reason=REASON
    )

    assert _call(webhooks, "GET", "/webhooks")[0] == 403
    assert _call(ratings, "GET", rating_path)[0] == 403
    assert _call(matches, "GET", "/matches")[0] == 200


# Direct submission: the set holds matches:write.


def test_narrowing_submitter_keeps_direct_authority_and_its_trial() -> None:
    application = _holding(ScopeSet.SUBMITTER)
    approve_direct(application, actor=reviewer(), reason=REASON)
    approve_direct(application, actor=reviewer(), reason=REASON)
    before = {name: getattr(_stored(application), name) for name in DIRECT_FIELDS}
    assert before["direct_approved_at"] is not None

    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.RESULTS_ONLY, reason=REASON
    )

    stored = _stored(application)
    assert stored.scope_set == ScopeSet.RESULTS_ONLY
    assert {name: getattr(stored, name) for name in DIRECT_FIELDS} == before
    assert has_direct_authority(stored)
    assert in_direct_trial(stored)


def test_it_may_be_approved_for_direct_submission() -> None:
    application = _holding(ScopeSet.RESULTS_ONLY)

    approve_direct(application, actor=reviewer(), reason=REASON)
    outcome = approve_direct(application, actor=reviewer(), reason=REASON)

    assert outcome == ApprovalOutcome.APPROVED
    assert has_direct_authority(application)


# The production access request.


@pytest.mark.parametrize(("requested", "asked"), APART)
def test_a_sideways_request_is_refused(requested: ScopeSet, asked: ScopeSet) -> None:
    application = _owned(requested)
    before = _values(application)
    assert application.user is not None

    with pytest.raises(InvalidScopeSet) as raised:
        request_production_access(
            actor=application.user,
            client_id=application.client_id,
            requested_scope_set=asked,
        )

    assert str(raised.value) == NARROWER_REQUEST
    assert _values(application) == before
    assert _events(application) == []


@pytest.mark.parametrize("requested", NARROW)
def test_each_narrower_request_may_rise_to_submitter(requested: ScopeSet) -> None:
    application = _owned(requested)
    assert application.user is not None

    assert request_production_access(
        actor=application.user,
        client_id=application.client_id,
        requested_scope_set=ScopeSet.SUBMITTER,
    )

    assert _stored(application).requested_scope_set == ScopeSet.SUBMITTER


# Approval.


@pytest.mark.parametrize("granted", NARROW)
def test_a_submitter_request_may_be_granted_either_narrower_set(
    granted: ScopeSet,
) -> None:
    application = _owned(ScopeSet.SUBMITTER)

    approve_application(application, actor=reviewer(), scope_set=granted, reason=REASON)

    assert _stored(application).scope_set == granted


@pytest.mark.parametrize(("requested", "granted"), APART)
def test_approval_grants_no_scope_that_was_not_requested(
    requested: ScopeSet, granted: ScopeSet
) -> None:
    application = _owned(requested)
    before = _values(application)

    with pytest.raises(ApprovalRefused) as raised:
        approve_application(
            application, actor=reviewer(), scope_set=granted, reason=REASON
        )

    assert str(raised.value) == WIDER_THAN_REQUESTED
    assert _values(application) == before
    assert _events(application) == []


@pytest.mark.parametrize(("held", "named"), APART)
def test_approval_never_moves_sideways(held: ScopeSet, named: ScopeSet) -> None:
    # The owner asked for submitter, so only the held set stands in the way.
    application = _holding(held)
    before = _values(application)

    with pytest.raises(ApprovalRefused) as raised:
        approve_application(
            application, actor=reviewer(), scope_set=named, reason=REASON
        )

    assert str(raised.value) == SCOPE_SETS_APART
    assert _values(application) == before
    assert _events(application) == []


@pytest.mark.parametrize(("held", "named"), APART)
def test_set_scope_set_never_moves_sideways(held: ScopeSet, named: ScopeSet) -> None:
    application = _holding(held)
    before = _values(application)

    with pytest.raises(ApprovalRefused) as raised:
        set_scope_set(application, actor=reviewer(), scope_set=named, reason=REASON)

    assert str(raised.value) == SCOPE_SETS_APART
    assert _values(application) == before
    assert _events(application) == []


@pytest.mark.parametrize(("held", "named"), APART)
def test_the_way_across_goes_through_submitter(held: ScopeSet, named: ScopeSet) -> None:
    application = _holding(held)

    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    set_scope_set(application, actor=reviewer(), scope_set=named, reason=REASON)

    assert _stored(application).scope_set == named


@pytest.mark.parametrize("narrow", NARROW)
def test_true_narrowing_and_widening_keep_their_own_texts(narrow: ScopeSet) -> None:
    wide = _holding(ScopeSet.SUBMITTER)
    with pytest.raises(ApprovalRefused) as narrowed:
        approve_application(wide, actor=reviewer(), scope_set=narrow, reason=REASON)
    assert str(narrowed.value) == NARROWER_BY_APPROVAL

    held = _holding(narrow)
    with pytest.raises(ApprovalRefused) as widened:
        set_scope_set(
            held, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )
    assert str(widened.value) == SCOPE_SET_WIDENS


def test_widening_a_platform_to_submitter_needs_two_moderators() -> None:
    platform = approve(
        reviewable_application(ScopeSet.SUBMITTER), ScopeSet.RESULTS_ONLY
    )
    first = reviewer()

    outcome = approve_application(
        platform, actor=first, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.FIRST_RECORDED
    assert _stored(platform).scope_set == ScopeSet.RESULTS_ONLY

    approve_application(
        platform, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert _stored(platform).scope_set == ScopeSet.SUBMITTER


def test_widening_needs_an_open_request() -> None:
    application = _holding(ScopeSet.RESULTS_ONLY)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])

    with pytest.raises(ApprovalRefused, match="has not asked"):
        approve_application(
            application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    open_request(application)
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert _stored(application).scope_set == ScopeSet.SUBMITTER


def test_narrowing_submitter_records_the_change() -> None:
    application = _holding(ScopeSet.SUBMITTER)

    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.RESULTS_ONLY, reason=REASON
    )

    (event,) = _events(application)
    assert event.action == AuditAction.OAUTH_APP_SCOPE_SET
    assert isinstance(event.before, dict)
    assert isinstance(event.after, dict)
    assert event.before["scope_set"] == ScopeSet.SUBMITTER
    assert event.after["scope_set"] == ScopeSet.RESULTS_ONLY


# The database.


def test_every_scope_set_column_accepts_the_value() -> None:
    application = approved_application(
        ScopeSet.RESULTS_ONLY, requested_scope_set=ScopeSet.RESULTS_ONLY
    )
    application.first_approved_at = timezone.now()
    application.first_approved_by = reviewer()
    application.first_approved_scope_set = ScopeSet.RESULTS_ONLY
    application.save(
        update_fields=[
            "first_approved_at",
            "first_approved_by",
            "first_approved_scope_set",
        ]
    )

    stored = _stored(application)
    assert stored.scope_set == "results_only"
    assert stored.requested_scope_set == "results_only"
    assert stored.first_approved_scope_set == "results_only"
