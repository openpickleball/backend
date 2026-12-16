"""A staff save naming an Organizer deleted after the form validated is
refused, never a server error (#633).

An Organizer with no application can be deleted. The form checks that
the Organizer exists before the save holds it, so a deletion in between
would otherwise fail the save's foreign key check at commit. Made-up
data only.
"""

import pytest

from apps.audit import admin_audit, services
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.admin import PartnerApplicationForm
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    change_url,
    form_data,
    staff_client,
    stored_row,
)
from apps.partners.tests.factories import PartnerApplicationFactory


@pytest.mark.django_db(transaction=True)
def test_a_save_naming_an_organizer_deleted_after_validation_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    organizer: Organizer = OrganizerFactory.create()
    client = staff_client()
    data = {**form_data(client, application), "organizer": organizer.pk}
    before = stored_row(application)
    # After the form's last check, the model's own (which also looks the
    # Organizer up).
    post_clean = PartnerApplicationForm._post_clean

    def validate_then_delete(form: PartnerApplicationForm) -> None:
        post_clean(form)
        Organizer.objects.filter(pk=organizer.pk).delete()

    monkeypatch.setattr(PartnerApplicationForm, "_post_clean", validate_then_delete)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)

    response = client.post(change_url(application), data)

    assert response.status_code == 403
    assert stored_row(application) == before
    assert Organizer.objects.filter(pk=organizer.pk).exists()
