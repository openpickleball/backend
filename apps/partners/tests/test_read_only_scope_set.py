"""A read-only Partner Application (#83): it reads ratings and never
writes a match. Made-up data only.

The read-only Scope Set holds ``ratings:read`` and ``webhooks:manage``,
never ``matches:write``. Its token works on every partner rating read,
the batch lookup by body included, and on its own webhook endpoints
(#84), which hold no player, match, or rating. Every other operation that
changes anything (every other non-GET operation in the API) refuses it
with 401 or 403.

It can never gain ``matches:write`` without a new review. Existing tests
already pin each part of that:

- the token endpoint refuses ``matches:write`` to a read-only
  application with 400 ``invalid_scope``
  (``test_token_endpoint.test_read_only_cannot_get_a_scope_outside_its_set``);
- ``set_scope_set`` never widens, and never past the requested set
  (``test_approval.test_set_scope_set_never_widens`` and
  ``test_set_scope_set_stays_within_the_requested_set``);
- widening needs a production access request for the wider set and a
  moderator's approval (``test_production_request
  .test_an_approved_application_asks_to_widen``,
  ``test_approval.test_widening_beyond_the_requested_set_is_refused``,
  ``test_widening_an_organizer_owned_application``, and
  ``test_widening_a_platform_needs_two_moderators``).
"""

import re
import secrets
from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from ninja.operation import Operation
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.matches.models import Match
from apps.partners.models import PartnerApplication
from apps.partners.scopes import SCOPE_SETS, Scope, ScopeSet
from apps.partners.tests.factories import approved_application
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.factories import make_history, make_state
from config.api import api

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

_PATH_PARAMETER = re.compile(r"\{[^}]+\}")

# Non-GET operations that only read, under a read scope a read-only token
# holds, so the walk leaves them out. The batch rating lookup by body
# takes its values in a JSON body because long platform player IDs do not
# fit in a request line; it is a read under ``ratings:read`` and changes
# nothing. The rating cards (#717, ADR 0149) are signed addresses: nothing
# is stored.
READS_BY_BODY = {"lookup_partner_ratings_by_body", "create_rating_cards"}

# The writes ``webhooks:manage`` allows: the application's own webhook
# endpoints (#84), and nothing else.
WEBHOOK_WRITES = {
    "create_webhook_endpoint",
    "update_webhook_endpoint",
    "delete_webhook_endpoint",
    "rotate_webhook_secret",
    "send_webhook_test_event",
}
LEFT_OUT = READS_BY_BODY | WEBHOOK_WRITES


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _read_only_token(application: PartnerApplication) -> str:
    """A made-up token holding every scope of the read-only Scope Set."""
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope=" ".join(sorted(SCOPE_SETS[ScopeSet.READ_ONLY])),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


@pytest.fixture
def raw() -> str:
    return _read_only_token(approved_application(ScopeSet.READ_ONLY))


def _headers(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def _non_gets() -> list[tuple[str, str, str]]:
    """(operation id, method, URL) of every non-GET operation in the API,
    each path parameter filled with a well-formed made-up code."""
    found = []
    for bound_router in api._get_bound_routers():
        for path, path_view in bound_router.path_operations.items():
            route = "/".join(part.strip("/") for part in (bound_router.prefix, path))
            url = "/api/v1/" + _PATH_PARAMETER.sub(
                lambda _: generate(CodeType.PLAYER), route.strip("/")
            )
            if path.endswith("/") or (not path and bound_router.prefix.endswith("/")):
                url += "/"
            operation: Operation
            for operation in path_view.operations:
                for method in operation.methods:
                    if method != "GET":
                        found.append((str(operation.operation_id), method, url))
    return found


def _writes() -> list[tuple[str, str, str]]:
    """Every non-GET operation but the ones in ``LEFT_OUT``."""
    return [entry for entry in _non_gets() if entry[0] not in LEFT_OUT]


def test_the_operations_left_out_exist_and_are_the_only_ones_left_out() -> None:
    every = _non_gets()
    walked = _writes()

    assert {operation_id for operation_id, _, _ in every} >= LEFT_OUT
    assert len(every) - len(walked) == len(LEFT_OUT)


def test_the_walk_covers_the_match_writes() -> None:
    operation_ids = {operation_id for operation_id, _, _ in _writes()}

    assert {
        "submit_partner_match",
        "update_partner_match",
        "void_partner_match",
        "vouch_for_partner_match",
        "create_match",
        "confirm_match",
        "create_results_file",
    } <= operation_ids


def test_a_read_only_token_is_refused_by_every_write(raw: str) -> None:
    for operation_id, method, url in _writes():
        response = Client().generic(
            method,
            url,
            "{}",
            content_type="application/json",
            headers=_headers(raw),
        )
        assert response.status_code in {401, 403}, (operation_id, response.status_code)
    assert not Match.objects.exists()


def test_a_read_only_token_cannot_submit_a_match(raw: str) -> None:
    response = Client().post(
        "/api/v1/partner/matches",
        "{}",
        content_type="application/json",
        headers=_headers(raw),
    )

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_a_read_only_token_reads_ratings(raw: str) -> None:
    player = PlayerFactory.create()
    make_state(player)
    make_history(player)
    headers = _headers(raw)

    batch = Client().get(
        "/api/v1/partner/ratings", {"player": player.public_code}, headers=headers
    )
    one = Client().get(
        f"/api/v1/partner/players/{player.public_code}/ratings", headers=headers
    )
    history = Client().get(
        f"/api/v1/partner/players/{player.public_code}/rating-history",
        headers=headers,
    )

    assert batch.status_code == one.status_code == history.status_code == 200
    assert batch.json()["results"][0]["found"] is True


def test_a_read_only_token_reads_ratings_by_body(raw: str) -> None:
    player = PlayerFactory.create()
    make_state(player)

    response = Client().post(
        "/api/v1/partner/ratings/lookup",
        {"player": [player.public_code]},
        content_type="application/json",
        headers=_headers(raw),
    )

    assert response.status_code == 200
    assert response.json()["results"][0]["found"] is True


def test_the_read_only_set_holds_no_match_scope() -> None:
    held = SCOPE_SETS[ScopeSet.READ_ONLY]

    assert Scope.MATCHES_WRITE not in held
    assert Scope.MATCHES_READ not in held
    assert Scope.RATINGS_READ in held
