"""The stored mark that an application is an AI assistant (issue #942).

``is_assistant`` is written only through ``update_fields``, by the
approval service. An assistant is a public client with no Scope Set at
any stage, and only an assistant's first approval may name none (check
constraints). Made-up data only.
"""

from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import (
    ASSISTANT_FIELDS,
    NOT_IN_FULL_SAVE,
    PartnerApplication,
)
from apps.partners.scopes import GRANTED_SCOPE_SETS, ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    assistant_application,
    mark_assistant,
    reviewable_application,
)

pytestmark = pytest.mark.django_db


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _write(application: PartnerApplication, **values: Any) -> None:
    for name, value in values.items():
        setattr(application, name, value)
    with transaction.atomic():
        application.save(update_fields=list(values))


def test_the_field_is_the_services_alone() -> None:
    assert ASSISTANT_FIELDS == ("is_assistant",)
    assert set(ASSISTANT_FIELDS) <= set(NOT_IN_FULL_SAVE)
    assert not PartnerApplication._meta.get_field("is_assistant").editable


def test_an_application_is_not_an_assistant_by_default() -> None:
    assert _stored(PartnerApplicationFactory.create()).is_assistant is False


def test_the_database_fills_the_column_for_code_from_before_it() -> None:
    """A rolling deploy's old code inserts rows without the column."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name = %s AND column_name = 'is_assistant'",
            [PartnerApplication._meta.db_table],
        )
        assert cursor.fetchone() == ("false",)


def test_a_new_application_cannot_start_as_an_assistant() -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplicationFactory.create(
            is_assistant=True, client_type=PartnerApplication.CLIENT_PUBLIC
        )


def test_a_full_save_cannot_mark_an_assistant() -> None:
    application = PartnerApplicationFactory.create()
    application.is_assistant = True

    application.save()

    assert _stored(application).is_assistant is False


def test_a_full_save_of_a_stale_copy_cannot_unmark_one() -> None:
    application = assistant_application()
    stale = _stored(application)
    stale.is_assistant = False

    stale.save()

    assert _stored(application).is_assistant is True


def test_an_assistant_is_a_public_client() -> None:
    application = assistant_application(approved=False)

    with pytest.raises(IntegrityError, match="assistant_shape"):
        _write(application, client_type=PartnerApplication.CLIENT_CONFIDENTIAL)


@pytest.mark.parametrize("name", ["scope_set", "requested_scope_set"])
@pytest.mark.parametrize("scope_set", GRANTED_SCOPE_SETS)
def test_an_assistant_has_no_scope_set(name: str, scope_set: ScopeSet) -> None:
    application = assistant_application()

    with pytest.raises(IntegrityError, match="assistant_shape"):
        _write(application, **{name: scope_set})


def test_an_assistants_first_approval_names_no_scope_set() -> None:
    application = assistant_application(approved=False)
    first = {
        "first_approved_at": timezone.now(),
        "first_approved_by": UserFactory.create(),
    }

    with pytest.raises(IntegrityError, match="assistant_shape"):
        _write(application, **first, first_approved_scope_set=ScopeSet.READ_ONLY)
    _write(application, **first, first_approved_scope_set=ScopeSet.NONE)


def test_only_an_assistants_first_approval_may_name_none() -> None:
    application = reviewable_application()

    with pytest.raises(IntegrityError, match="first_approval_whole"):
        _write(
            application,
            first_approved_at=timezone.now(),
            first_approved_by=UserFactory.create(),
        )


def test_a_public_client_that_is_not_an_assistant_may_exist() -> None:
    application = PartnerApplicationFactory.create(
        client_type=PartnerApplication.CLIENT_PUBLIC,
        requested_scope_set=ScopeSet.READ_ONLY,
    )

    assert _stored(application).is_assistant is False
    assert mark_assistant(application).is_assistant is True
