"""Sign-up may take the player's own estimated rating (issue #862).

Optional on both clients and on provider sign-up. A bad value gets a fixed
400 on ``estimated_rating`` and creates nothing. A good one reaches the
Player whichever path makes it, with the time of sign-up. Made-up data
only.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    SESSION_EMAIL,
    SIGNUP_DETAILS,
    VERIFY_PREFIX,
    HeadlessSession,
    app_headers,
    csrf_header,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.social import provider_login
from apps.players.estimate import DECIMALS_MESSAGE, NUMBER_MESSAGE
from apps.players.models import Player, SignupHold
from apps.players.signup import (
    SIGNUP_DETAILS_SESSION_KEY,
    SIGNUP_REFUSED_SESSION_KEY,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

CLIENTS = [APP, BROWSER]
ESTIMATE = Decimal("3.25")
BAD_VALUES = [
    (9, "max_value", NUMBER_MESSAGE),
    (1.99, "min_value", NUMBER_MESSAGE),
    ("abc", "invalid", NUMBER_MESSAGE),
    (3.333, "max_decimal_places", DECIMALS_MESSAGE),
    (True, "invalid", NUMBER_MESSAGE),
    ([], "invalid", NUMBER_MESSAGE),
    ([3], "invalid", NUMBER_MESSAGE),
    ({}, "invalid", NUMBER_MESSAGE),
]


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _store(session: HeadlessSession) -> SessionBase:
    if session.base == APP:
        return SessionStore(session_key=session.token)
    return session.client.session


def _verify_key() -> str:
    return key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)


def _signed_up_before(delta: timedelta) -> Any:
    """Move the stored sign-up to ``delta`` ago, and return its time."""
    then = timezone.now() - delta
    SignupHold.objects.update(created_at=then)
    return then


@pytest.mark.parametrize("base", CLIENTS)
@pytest.mark.parametrize("value", [3.25, "3.25", " 3.25 "])
def test_signup_stores_the_estimate(base: str, value: object) -> None:
    before = timezone.now()
    session = HeadlessSession(base)

    assert session.signup(estimated_rating=value).status_code == 401

    hold = SignupHold.objects.get()
    assert hold.estimated_rating == ESTIMATE
    assert before <= hold.created_at <= timezone.now()
    held = _store(session)[SIGNUP_DETAILS_SESSION_KEY]
    assert held["estimated_rating"] == "3.25"


@pytest.mark.parametrize("base", CLIENTS)
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"estimated_rating": None},
        {"estimated_rating": ""},
        {"estimated_rating": "  "},
    ],
    ids=["left out", "null", "empty", "blank"],
)
def test_signup_works_without_an_estimate(base: str, fields: dict[str, Any]) -> None:
    session = HeadlessSession(base)

    assert session.signup(**fields).status_code == 401
    HeadlessSession(base).post("auth/email/verify", {"key": _verify_key()})

    player = Player.objects.get()
    assert player.estimated_rating is None
    assert player.estimated_rating_given_at is None


def _assert_refused(response: Any, code: str, message: str) -> None:
    assert response.status_code == 400
    assert response.json()["errors"] == [
        {"message": message, "code": code, "param": "estimated_rating"}
    ]


@pytest.mark.parametrize("base", CLIENTS)
@pytest.mark.parametrize(("value", "code", "message"), BAD_VALUES)
def test_a_bad_estimate_is_refused_and_creates_nothing(
    base: str, value: object, code: str, message: str
) -> None:
    session = HeadlessSession(base)

    _assert_refused(session.signup(estimated_rating=value), code, message)

    assert not get_user_model().objects.exists()
    assert not SignupHold.objects.exists()
    assert mail.outbox == []
    if session.base == BROWSER or session.token:
        assert SIGNUP_DETAILS_SESSION_KEY not in _store(session)
        assert SIGNUP_REFUSED_SESSION_KEY not in _store(session)
    # The session is not flagged: the same sign-up without it works.
    assert session.signup().status_code == 401
    assert get_user_model().objects.count() == 1


@pytest.mark.parametrize("base", CLIENTS)
def test_verifying_on_another_device_keeps_the_estimate_and_its_time(
    base: str,
) -> None:
    HeadlessSession(base).signup(estimated_rating=3.25)
    key = _verify_key()
    signed_up_at = _signed_up_before(timedelta(days=3))

    HeadlessSession(base).post("auth/email/verify", {"key": key})

    player = Player.objects.get()
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at == signed_up_at


@pytest.mark.parametrize("base", CLIENTS)
def test_an_empty_create_confirms_the_waiting_estimate(base: str) -> None:
    HeadlessSession(base).signup(estimated_rating=3.25)
    verify_key = _verify_key()
    signed_up_at = _signed_up_before(timedelta(days=3))
    resetting = HeadlessSession(base)
    resetting.post("auth/password/request", {"email": SESSION_EMAIL})
    reset_key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    resetting.post("auth/password/reset", {"key": reset_key, "password": NEW_PASSWORD})
    HeadlessSession(base).post("auth/email/verify", {"key": verify_key})
    assert not Player.objects.exists()
    session = HeadlessSession(base)
    assert session.login(SESSION_EMAIL, NEW_PASSWORD).status_code == 200
    headers = (
        csrf_header(session.client) if base == BROWSER else app_headers(session.token)
    )

    # The owner sees what an empty create confirms (ADR 0094).
    waiting = session.client.get("/api/v1/me/signup-details", headers=headers)
    assert waiting.json()["estimated_rating"] == "3.25"
    created = session.client.post(
        "/api/v1/me/player", {}, content_type="application/json", headers=headers
    )

    assert created.status_code == 201, created.content
    assert created.json()["estimated_rating"] == "3.25"
    assert Player.objects.get().estimated_rating_given_at == signed_up_at


@pytest.mark.parametrize("base", CLIENTS)
def test_under_13_with_an_estimate_is_refused_and_stores_nothing(base: str) -> None:
    session = HeadlessSession(base)

    response = session.signup(birth_year=2024, birth_month=1, estimated_rating=3.25)

    assert response.status_code == 400
    assert [e["code"] for e in response.json()["errors"]] == ["signup_refused"]
    assert not get_user_model().objects.exists()
    assert not SignupHold.objects.exists()
    if session.base == BROWSER or session.token:
        assert SIGNUP_DETAILS_SESSION_KEY not in _store(session)


@pytest.mark.parametrize("base", CLIENTS)
def test_a_taken_address_stores_no_estimate_and_answers_as_a_new_one(
    base: str,
) -> None:
    new = HeadlessSession(base).signup(
        email="another.new@example.org", estimated_rating=3.25
    )
    SignupHold.objects.all().delete()
    UserFactory.create(email=SESSION_EMAIL)

    taken = HeadlessSession(base).signup(estimated_rating=3.25)

    assert taken.status_code == new.status_code == 401
    assert taken.json()["data"] == new.json()["data"]
    assert taken.json()["meta"].keys() == new.json()["meta"].keys()
    assert not SignupHold.objects.exists()


# Provider sign-up

PROVIDER_EMAIL = "provider.estimate@example.org"


def _provider_signup(verified: bool, estimate: object) -> Any:
    session = HeadlessSession(BROWSER)
    provider_login(session, email=PROVIDER_EMAIL, verified=verified)
    return session.post(
        "auth/provider/signup",
        {"email": PROVIDER_EMAIL, **SIGNUP_DETAILS, "estimated_rating": estimate},
    )


def test_a_provider_signup_with_a_verified_address_keeps_the_estimate() -> None:
    before = timezone.now()

    assert _provider_signup(True, 3.25).status_code == 200

    player = Player.objects.get()
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at is not None
    assert before <= player.estimated_rating_given_at <= timezone.now()


def test_a_provider_signup_with_an_unverified_address_keeps_the_estimate() -> None:
    assert _provider_signup(False, 3.25).status_code == 401
    assert not Player.objects.exists()
    signed_up_at = _signed_up_before(timedelta(days=1))

    HeadlessSession(BROWSER).post("auth/email/verify", {"key": _verify_key()})

    player = Player.objects.get()
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at == signed_up_at


@pytest.mark.parametrize("estimate", [None, ""])
def test_a_provider_signup_works_without_an_estimate(estimate: object) -> None:
    assert _provider_signup(True, estimate).status_code == 200

    assert Player.objects.get().estimated_rating is None


def test_a_provider_signup_refuses_a_bad_estimate() -> None:
    _assert_refused(_provider_signup(True, 9), "max_value", NUMBER_MESSAGE)

    assert not get_user_model().objects.exists()


# The account API document


def test_the_document_lists_an_optional_described_field_without_an_example() -> None:
    spec = Client().get("/_allauth/openapi.json").json()
    base_signup = spec["components"]["schemas"]["BaseSignup"]

    assert "estimated_rating" not in base_signup["required"]
    field = base_signup["properties"]["estimated_rating"]
    assert field["type"] == "string"
    assert "own estimate" in field["description"]
    assert "example" not in json.dumps(field)


def test_the_document_says_who_sees_the_estimate() -> None:
    """Not "only the player": the maintainer's evaluation export for scoring
    holds it too (ADR 0157)."""
    spec = Client().get("/_allauth/openapi.json").json()
    properties = spec["components"]["schemas"]["BaseSignup"]["properties"]
    description = properties["estimated_rating"]["description"]

    assert "Only the player" not in description
    assert description.endswith("No other player and no partner application sees it.")
