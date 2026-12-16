"""A staff add naming an Organizer deleted after the form validated is
refused, never a server error (#633).

An Organizer with no application can be deleted. The add form checks
that the Organizer exists before the save holds it, so a deletion in
between would otherwise fail the insert's foreign key check at commit.
Made-up data only.
"""

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit, services
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.admin import PartnerApplicationForm
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import staff_client

ADD = "admin:partners_partnerapplication_add"


def _add_data(client: Client, owner: User, organizer: Organizer) -> dict[str, object]:
    """What the add page would post, naming ``owner`` and ``organizer``."""
    page = client.get(reverse(ADD))
    assert page.status_code == 200
    form = page.context["adminform"].form
    return {
        **{
            name: form[name].value()
            for name in form.fields
            if form[name].value() is not None
        },
        "name": "Made-up Added App",
        "client_type": PartnerApplication.CLIENT_CONFIDENTIAL,
        "authorization_grant_type": PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        "user": owner.pk,
        "organizer": organizer.pk,
    }


@pytest.mark.django_db(transaction=True)
def test_an_add_naming_an_organizer_deleted_after_validation_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organizer: Organizer = OrganizerFactory.create()
    client = staff_client()
    data = _add_data(client, UserFactory.create(), organizer)
    count = PartnerApplication.objects.count()
    # After the form's last check, the model's own (which also looks the
    # Organizer up).
    post_clean = PartnerApplicationForm._post_clean

    def validate_then_delete(form: PartnerApplicationForm) -> None:
        post_clean(form)
        Organizer.objects.filter(pk=organizer.pk).delete()

    monkeypatch.setattr(PartnerApplicationForm, "_post_clean", validate_then_delete)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)

    response = client.post(reverse(ADD), data)

    assert response.status_code == 403
    assert PartnerApplication.objects.count() == count
    assert Organizer.objects.filter(pk=organizer.pk).exists()
