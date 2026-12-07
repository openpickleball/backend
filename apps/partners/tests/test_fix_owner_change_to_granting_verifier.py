"""An application's owner cannot become the verifier of an Organizer
that granted it (#231, ADR 0118).

Staff may grant an unreviewed application, then change its owner in the
admin before review. ``PartnerApplication.clean()`` refuses an owner who
verified any Organizer that granted the application, on ``user``, the
field the admin form shows. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.test import RequestFactory

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.partners.models import VERIFIER_APPLICATION_MESSAGE, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)

pytestmark = pytest.mark.django_db


def _granted_application() -> tuple[PartnerApplication, Any]:
    organizer = verified_organizer()
    application = PartnerApplicationFactory.create(user=UserFactory.create())
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    return PartnerApplication.objects.get(pk=application.pk), organizer.verified_by


def test_full_clean_refuses_the_granting_verifier_as_owner() -> None:
    application, verifier = _granted_application()
    application.user = verifier

    with pytest.raises(ValidationError) as error:
        application.full_clean()

    assert error.value.message_dict["user"] == [VERIFIER_APPLICATION_MESSAGE]


def test_full_clean_keeps_another_owner() -> None:
    application, _verifier = _granted_application()
    application.user = UserFactory.create()

    application.full_clean()


def test_the_admin_change_form_refuses_the_granting_verifier_as_owner() -> None:
    application, verifier = _granted_application()
    superuser = UserFactory.create(is_staff=True, is_superuser=True)
    request = RequestFactory().get("/")
    request.user = superuser
    model_admin = admin.site._registry[PartnerApplication]
    form_class = model_admin.get_form(request, application, change=True)
    unbound = form_class(instance=application)
    assert "user" in unbound.fields
    data = {
        name: unbound[name].value()
        for name in unbound.fields
        if unbound[name].value() is not None
    }
    data["user"] = verifier.pk

    form = form_class(data=data, instance=application)

    assert not form.is_valid()
    assert form.errors["user"] == [VERIFIER_APPLICATION_MESSAGE]
