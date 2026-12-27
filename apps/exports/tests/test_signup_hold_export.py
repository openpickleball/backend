"""The data export holds the stored signup details while they exist (#476,
ADR 0094). Made-up data only."""

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.players.signup import SignupDetails, store_signup_hold

pytestmark = pytest.mark.django_db

DETAILS = SignupDetails(
    birth_year=1989,
    birth_month=9,
    gender_division="womens",
    first_name="Made",
    last_name="Upholden",
    city="Lakeview",
    region="Oregon",
)


def test_the_section_is_null_without_a_row() -> None:
    assert build_export(UserFactory.create()).signup_hold is None


def test_the_section_holds_the_accounts_own_row() -> None:
    account = UserFactory.create()
    hold = store_signup_hold(account, DETAILS)
    store_signup_hold(
        UserFactory.create(),
        SignupDetails(1970, 1, "mens", "Other", "Person", "", ""),
    )

    section = build_export(account).signup_hold

    assert section is not None
    assert section.model_dump() == {
        "first_name": "Made",
        "last_name": "Upholden",
        "birth_year": 1989,
        "birth_month": 9,
        "gender_division": "womens",
        "city": "Lakeview",
        "region": "Oregon",
        "estimated_rating": None,
        "created_at": hold.created_at,
    }
