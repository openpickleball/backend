"""``PartnerAuth()`` with neither ``scopes`` nor ``any_of`` says that it
needs one, not that both were given (#231). No database needed."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from apps.partners.auth import PartnerAuth
from apps.partners.scopes import Scope


def test_neither_scopes_nor_any_of_names_the_missing_argument() -> None:
    with pytest.raises(ImproperlyConfigured) as error:
        PartnerAuth()

    assert str(error.value) == "PartnerAuth needs scopes or any_of."


def test_both_still_say_not_both() -> None:
    with pytest.raises(ImproperlyConfigured) as error:
        PartnerAuth(scopes=[Scope.MATCHES_READ], any_of=[[Scope.MATCHES_WRITE]])

    assert str(error.value) == "PartnerAuth takes scopes or any_of, not both."
