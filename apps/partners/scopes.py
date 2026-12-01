"""The OAuth scopes and the named Scope Sets (issues #27 and #28).

``Scope`` is the one list of scope names. ``PartnerAuth``
(``apps.partners.auth``) accepts only these names, so an operation cannot
declare a scope that does not exist, and ``OAUTH2_PROVIDER["SCOPES"]`` is
built from ``SCOPE_DESCRIPTIONS``, so the token endpoint issues the same
names.

An application holds the scopes of its Scope Set
(``PartnerApplication.scope_set``) while it is approved, and none
otherwise (``scopes_for``). The token endpoint never issues a scope
outside that set, and ``PartnerAuth`` checks the set again on every
request, so a narrowed set takes effect at once. A later set (a player's
read scope, #250; account linking, #75) is one more entry in
``SCOPE_SETS``.

This module imports no models: settings import it.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from django.db.models import TextChoices

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication


class Scope(StrEnum):
    """An OAuth scope, by its name on the wire."""

    MATCHES_READ = "matches:read"
    MATCHES_WRITE = "matches:write"
    RATINGS_READ = "ratings:read"
    PROFILE_READ = "profile:read"
    WEBHOOKS_MANAGE = "webhooks:manage"


# Plain language, for partners and the admin.
SCOPE_DESCRIPTIONS: Mapping[Scope, str] = MappingProxyType(
    {
        Scope.MATCHES_READ: "Read the matches the application submitted.",
        Scope.MATCHES_WRITE: "Submit and change matches.",
        Scope.RATINGS_READ: "Read OPEN ratings.",
        Scope.PROFILE_READ: (
            "Read the OPEN ID and profile link of the player who linked their account."
        ),
        Scope.WEBHOOKS_MANAGE: "Set up and change webhooks.",
    }
)


class ScopeSet(TextChoices):
    """The named set of scopes an approved application may hold."""

    NONE = "", "No scopes"
    READ_ONLY = "read_only", "Read only"
    SUBMITTER = "submitter", "Submitter"


SCOPE_SETS: Mapping[ScopeSet, frozenset[Scope]] = MappingProxyType(
    {
        ScopeSet.READ_ONLY: frozenset({Scope.RATINGS_READ, Scope.WEBHOOKS_MANAGE}),
        ScopeSet.SUBMITTER: frozenset(Scope),
    }
)


def scopes_for(application: "PartnerApplication | None") -> frozenset[Scope]:
    """The scopes ``application`` may hold now.

    Its Scope Set's scopes while it is approved (``is_approved``: not
    suspended or revoked either). None for no application, an unapproved,
    suspended, or revoked one, or an empty or unknown Scope Set.
    """
    if application is None or not application.is_approved:
        return frozenset()
    try:
        scope_set = ScopeSet(application.scope_set)
    except ValueError:
        return frozenset()
    return SCOPE_SETS.get(scope_set, frozenset())
