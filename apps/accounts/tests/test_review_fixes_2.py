"""Regression tests for delta-review findings on issue #3 (U1, U2)."""

import re

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import aauthenticate, authenticate
from django.db import IntegrityError, transaction

from apps.accounts.models import User

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"
# Capital sigma at the end of a word: str.lower() turns it into final sigma
# (U+03C2), while Postgres LOWER() gives plain sigma (U+03C3).
CAPITAL_SIGMA = "a@ΑΣ-b.example.org"
SIGMA = "a@ασ-b.example.org"


# U1: lowercasing matches Postgres LOWER, character by character.
#
# Rewritten in round R3 (user-approved): email addresses are ASCII-only,
# so Greek addresses are rejected. Normalization still lowercases per
# character, which these tests keep guarding.


def test_capital_sigma_lowers_per_character_and_is_rejected() -> None:
    assert User.objects.normalize_email(CAPITAL_SIGMA) == SIGMA
    with pytest.raises(
        ValueError,
        match=re.escape("Email addresses may contain only ASCII characters."),
    ):
        User.objects.create_user(CAPITAL_SIGMA, password=PASSWORD)
    assert authenticate(None, username=SIGMA, password=PASSWORD) is None


def test_sigma_variant_is_rejected() -> None:
    with pytest.raises(
        ValueError,
        match=re.escape("Email addresses may contain only ASCII characters."),
    ):
        User.objects.create_user(SIGMA, password=PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User(email=SIGMA).save()
    assert User.objects.count() == 0


# U2: a non-string login identifier is a failed login, not a crash.


@pytest.fixture
def ann() -> User:
    return User.objects.create_user("ann@example.org", password=PASSWORD)


@pytest.mark.usefixtures("ann")
def test_authenticate_with_int_returns_none() -> None:
    assert authenticate(None, username=123, password=PASSWORD) is None


@pytest.mark.usefixtures("ann")
def test_authenticate_with_list_returns_none() -> None:
    assert authenticate(None, username=["ann@example.org"], password=PASSWORD) is None


@pytest.mark.usefixtures("ann")
def test_aauthenticate_with_int_returns_none() -> None:
    async def check() -> None:
        assert await aauthenticate(None, username=123, password=PASSWORD) is None

    async_to_sync(check)()


@pytest.mark.usefixtures("ann")
def test_aauthenticate_with_list_returns_none() -> None:
    async def check() -> None:
        assert (
            await aauthenticate(None, username=["ann@example.org"], password=PASSWORD)
            is None
        )

    async_to_sync(check)()
