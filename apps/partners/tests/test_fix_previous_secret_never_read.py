"""The previous client secret's hash is never read into the data export
and never shown in the admin (#118, criterion 2, review finding).

During an overlap the previous hash is a live credential: the export
builder must not load it, as it does not load ``client_secret``, and
neither the export nor the admin change page may hold either hash or
the raw rotated secret. Secrets are made up.
"""

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.partners.models import PartnerApplication
from apps.partners.secrets import rotate_client_secret
from apps.partners.tests.factories import PartnerApplicationFactory, approve

pytestmark = pytest.mark.django_db

OLD = "made-up-old-client-secret-for-tests"


def _rotated() -> tuple[PartnerApplication, User, list[str]]:
    """A rotated application, its owner, and every secret value: the raw
    new and old secrets and both stored hashes."""
    owner: User = UserFactory.create(mfa=True)
    application = approve(
        PartnerApplicationFactory.create(user=owner, client_secret=OLD)
    )
    new = rotate_client_secret(actor=owner, client_id=application.client_id)
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.previous_client_secret
    values = [
        new.client_secret,
        OLD,
        stored.client_secret,
        stored.previous_client_secret,
    ]
    return application, owner, values


def test_the_export_never_reads_either_secret_column() -> None:
    _, owner, _ = _rotated()

    with CaptureQueriesContext(connection) as queries:
        build_export(owner)

    for query in queries.captured_queries:
        sql = query["sql"]
        assert '."previous_client_secret"' not in sql
        assert '."client_secret"' not in sql


def test_the_export_holds_no_secret_or_hash() -> None:
    _, owner, values = _rotated()

    text = build_export(owner).model_dump_json()

    for value in values:
        assert value not in text


def test_the_admin_change_page_holds_no_secret_or_hash() -> None:
    application, _, values = _rotated()
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    response = client.get(
        reverse("admin:partners_partnerapplication_change", args=[application.pk])
    )

    assert response.status_code == 200
    text = response.content.decode()
    for value in values:
        assert value not in text
