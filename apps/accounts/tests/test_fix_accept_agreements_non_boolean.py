"""The accept operation answers a value that is not JSON ``true`` the
same way for every type (#237, ADR 0082 item 4).

A pending agreement sent as a string, a number, or any other non-``true``
value gets sign-up's fixed message with code ``required`` on its field,
like missing, null, or ``false``. A field for an agreement that is not
pending is ignored whatever its type. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.forms import ACCEPT_PRIVACY, ACCEPT_TERMS
from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

AGREEMENTS = "/api/v1/accounts/me/agreements"


def _client(**fields: Any) -> tuple[Any, Client]:
    account = UserFactory.create(**fields)
    client = Client()
    client.force_login(account)
    return account, client


def _post(client: Client, body: dict[str, Any]) -> Any:
    return client.post(AGREEMENTS, body, content_type="application/json")


@pytest.mark.parametrize("value", ["true", 1, "yes", [True], {"a": True}])
def test_a_pending_agreement_sent_as_another_type_gets_the_fixed_message(
    value: Any,
) -> None:
    account, client = _client(agreements=False)

    response = _post(client, {"accepted_terms": value, "accepted_privacy": True})

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {
                "field": "body.accepted_terms",
                "code": "required",
                "message": ACCEPT_TERMS,
            }
        ],
    }
    assert not AgreementAcceptance.objects.filter(account=account).exists()


def test_both_pending_and_sent_as_strings_is_two_fixed_errors() -> None:
    account, client = _client(agreements=False)

    response = _post(client, {"accepted_terms": "true", "accepted_privacy": "true"})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "body.accepted_terms", "code": "required", "message": ACCEPT_TERMS},
        {
            "field": "body.accepted_privacy",
            "code": "required",
            "message": ACCEPT_PRIVACY,
        },
    ]
    assert not AgreementAcceptance.objects.filter(account=account).exists()


@pytest.mark.parametrize("value", ["true", 1, "no", None, False])
def test_a_field_for_an_agreement_not_pending_is_ignored_whatever_its_type(
    value: Any,
) -> None:
    account, client = _client()
    before = AgreementAcceptance.objects.filter(account=account).count()

    response = _post(client, {"accepted_terms": value})

    assert response.status_code == 200
    assert AgreementAcceptance.objects.filter(account=account).count() == before


def test_a_wrong_type_for_the_other_agreement_does_not_block_the_pending_one(
    settings: Any,
) -> None:
    account, client = _client()
    settings.PRIVACY_POLICY_VERSION += 1

    response = _post(client, {"accepted_terms": "true", "accepted_privacy": True})

    assert response.status_code == 200
    assert AgreementAcceptance.objects.filter(
        account=account, version=settings.PRIVACY_POLICY_VERSION
    ).exists()


def test_the_document_shows_both_fields_as_optional_booleans() -> None:
    document = Client().get("/api/v1/openapi.json").json()
    operation = document["paths"][AGREEMENTS]["post"]
    ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    schema = document["components"]["schemas"][ref.rsplit("/", 1)[1]]

    assert schema.get("required", []) == []
    for field in ("accepted_terms", "accepted_privacy"):
        assert schema["properties"][field]["type"] == "boolean", field
