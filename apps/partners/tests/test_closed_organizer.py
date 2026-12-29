"""A closed Organizer owns and grants no Partner Application (#889).
Made-up data only."""

import pytest
from django.core.exceptions import ValidationError

from apps.clubs.models import CLOSED_ORGANIZER_MESSAGE, Organizer
from apps.clubs.tests.factories import OrganizerFactory, closed_organizer
from apps.partners.admin import PartnerApplicationForm
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.admin_overlap import change_url, form_data, staff_client
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

REFUSED = {"organizer": [CLOSED_ORGANIZER_MESSAGE]}


def test_a_closed_organizer_grants_no_application() -> None:
    grant = OrganizerApplicationGrant(
        organizer=closed_organizer(), application=PartnerApplicationFactory.create()
    )

    for refused in (grant.clean, grant.save):
        with pytest.raises(ValidationError) as caught:
            refused()
        assert caught.value.message_dict == REFUSED

    assert not OrganizerApplicationGrant.objects.exists()


@pytest.mark.parametrize("owner", [True, False])
def test_a_new_application_cannot_belong_to_a_closed_organizer(owner: bool) -> None:
    application = PartnerApplicationFactory.build(organizer=closed_organizer())
    if owner:
        application.user = PartnerApplicationFactory.create().user
    else:
        application.user = None
    stored = PartnerApplication.objects.count()

    for refused in (application.clean, application.save):
        with pytest.raises(ValidationError) as caught:
            refused()
        assert caught.value.message_dict == REFUSED

    assert PartnerApplication.objects.count() == stored


@pytest.mark.parametrize("update_fields", [None, ["organizer"], ["organizer_id"]])
def test_an_application_cannot_move_to_a_closed_organizer(
    update_fields: list[str] | None,
) -> None:
    application = PartnerApplicationFactory.create()
    application.organizer = closed_organizer()

    with pytest.raises(ValidationError) as caught:
        application.save(update_fields=update_fields)

    assert caught.value.message_dict == REFUSED
    application.refresh_from_db()
    assert application.organizer_id is None


def test_a_save_that_does_not_write_the_organizer_is_not_refused() -> None:
    application = PartnerApplicationFactory.create()
    application.organizer = closed_organizer()
    application.name = "Made-up New Name"

    application.save(update_fields=["name"])

    application.refresh_from_db()
    assert application.name == "Made-up New Name"


def test_a_staff_save_naming_an_organizer_closed_after_validation_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = PartnerApplicationFactory.create()
    organizer = OrganizerFactory.create()
    client = staff_client()
    data = {**form_data(client, application), "organizer": organizer.pk}
    post_clean = PartnerApplicationForm._post_clean

    def validate_then_close(form: PartnerApplicationForm) -> None:
        post_clean(form)
        closed = closed_organizer()
        Organizer.objects.filter(pk=organizer.pk).update(closed_at=closed.closed_at)

    monkeypatch.setattr(PartnerApplicationForm, "_post_clean", validate_then_close)

    response = client.post(change_url(application), data)

    assert response.status_code == 403
    application.refresh_from_db()
    assert application.organizer_id is None
