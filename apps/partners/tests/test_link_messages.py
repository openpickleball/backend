"""Partner links refuse a bad id without echoing it (issue #29, #162).

Django's foreign key messages name the submitted id: an unknown id gets
"<model> instance with id <value> is not a valid choice.", and an id of
the wrong type gets the target key's "'<value>' value must be an
integer.". Each partner link gives fixed text instead. Made-up data only.
"""

from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import models

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

MARKER = "zqxjmarker"
UNKNOWN_ID = 987654321
BAD_IDS = [UNKNOWN_ID, MARKER]
SECRET = "made-up-client-secret-for-tests-only"

ORGANIZER = "Choose an existing organizer."
ACCOUNT = "Choose an existing account."
APPLICATION = "Choose an existing partner application."


def _messages(instance: models.Model) -> dict[str, list[str]]:
    with pytest.raises(ValidationError) as excinfo:
        instance.full_clean()
    return excinfo.value.message_dict


def _assert_fixed(instance: models.Model, field: str, expected: str) -> None:
    messages = _messages(instance)
    assert messages[field] == [expected]
    text = " ".join(" ".join(items) for items in messages.values())
    assert MARKER not in text
    assert str(UNKNOWN_ID) not in text


def _application(**links: Any) -> PartnerApplication:
    return PartnerApplication(
        name="Made-up Link App",
        client_type=PartnerApplication.CLIENT_CONFIDENTIAL,
        authorization_grant_type=PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        client_secret=SECRET,
        **links,
    )


@pytest.mark.parametrize("bad", BAD_IDS)
def test_application_organizer_bad_id(bad: int | str) -> None:
    _assert_fixed(_application(organizer_id=bad), "organizer", ORGANIZER)


@pytest.mark.parametrize("bad", BAD_IDS)
def test_application_user_bad_id(bad: int | str) -> None:
    _assert_fixed(_application(user_id=bad), "user", ACCOUNT)


@pytest.mark.parametrize("field", ["approved_by", "first_approved_by"])
@pytest.mark.parametrize("bad", BAD_IDS)
def test_application_reviewer_bad_id(field: str, bad: int | str) -> None:
    _assert_fixed(_application(**{f"{field}_id": bad}), field, ACCOUNT)


def test_a_valid_application_still_cleans() -> None:
    application = _application(
        organizer=OrganizerFactory.create(), user=UserFactory.create()
    )

    application.full_clean()


def test_the_secret_check_still_runs_with_a_bad_link() -> None:
    application = _application(organizer_id=MARKER)
    application.client_secret = "   "

    messages = _messages(application)

    assert messages["organizer"] == [ORGANIZER]
    assert messages["client_secret"] == ["Enter a client secret."]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_grant_organizer_bad_id(bad: int | str) -> None:
    grant = OrganizerApplicationGrant(
        organizer_id=bad, application=PartnerApplicationFactory.create()
    )
    _assert_fixed(grant, "organizer", ORGANIZER)


@pytest.mark.parametrize("bad", BAD_IDS)
def test_grant_application_bad_id(bad: int | str) -> None:
    grant = OrganizerApplicationGrant(
        organizer=OrganizerFactory.create(), application_id=bad
    )
    _assert_fixed(grant, "application", APPLICATION)
