"""An OAuth error that no list names counted as ``other`` in the partner
errors, which all staff see. Only superusers may see how often OPEN refuses a
token (#808, #816, OD26). Made-up data only."""

import base64
import json

import pytest
from django.test import Client

from apps.partners.tests.factories import approved_application
from config import request_counters
from config.security_counts import REASONS, Kind
from config.tests.counter_store import CounterStore

SECRET = "made-up-client-secret"


@pytest.mark.django_db
def test_od26_an_oauth_error_without_a_name_counts_no_partner_code(
    client: Client, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tuple(r for r in REASONS[Kind.PARTNER_TOKENS] if r != "invalid_target")
    monkeypatch.setitem(REASONS, Kind.PARTNER_TOKENS, named)
    application = approved_application(client_secret=SECRET)
    basic = base64.b64encode(f"{application.client_id}:{SECRET}".encode()).decode()

    response = client.post(
        "/oauth/token/",
        {
            "grant_type": "client_credentials",
            "scope": "matches:write",
            "resource": "foo",
        },
        headers={"Authorization": f"Basic {basic}"},
    )

    assert response.status_code == 400
    assert json.loads(response.content)["error"] == "invalid_target"
    request_counters.flush()
    counted = {name for fields in counter_store.hashes.values() for name in fields}
    # Superusers see it on the Security tab.
    assert "partner_tokens:other" in counted
    assert "result:partner:4xx" in counted
    assert not [n for n in counted if n.startswith(("partner:", "partner_field:"))]
