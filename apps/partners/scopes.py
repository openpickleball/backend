"""The OAuth scopes and the named Scope Sets (issues #27 and #28).

``Scope`` is the one list of scope names. ``PartnerAuth``
(``apps.partners.auth``) accepts only these names, so an operation cannot
declare a scope that does not exist, and ``OAUTH2_PROVIDER["SCOPES"]`` is
built from ``SCOPE_DESCRIPTIONS``, so the token endpoint issues the same
names.

An application holds the scopes of its Scope Set
(``PartnerApplication.scope_set``) while it is approved, and none
otherwise (``scopes_for``). A client credentials token never holds a
scope outside that set, and ``PartnerAuth`` checks the set again on every
request, so a narrowed set takes effect at once (a player's token is
held to the linking scopes instead, below). Every set names its scopes
one by one, so a scope added to ``Scope`` reaches no approved application
until a set names it (#678). A later set (a player's read scope, #250) is
one more entry in ``SCOPE_SETS``.

Two sets need not be one inside the other: neither read only nor results
only (#678) holds the other. Code that compares two sets compares their
scopes, and "not narrower" never means "wider".

Log in with OPEN (#75) issues tokens for a player through the
authorization code grant. Such a token holds only ``LINKING_SCOPES``, and
only while its application is approved, linking-approved
(``linking_approved_at``), and a confidential client
(``linking_scopes_for``). The linking scopes come from the linking
approval, not the Scope Set, so a read-only platform can link; the Scope
Set still governs client credentials tokens (``scopes_for``).
``CONSENT_DESCRIPTIONS`` tells the player, in plain language, what each
linking scope lets the platform see. A token never gains a scope: a
player who linked before a scope existed is asked again when the platform
asks for it (ADR 0116). ``eligibility:read`` is a scope of its own for that
reason (#563, ADR 0132).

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
    ELIGIBILITY_READ = "eligibility:read"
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
        Scope.ELIGIBILITY_READ: (
            "Read the OPEN ID, age, and gender division of the player who "
            "linked their account, to check event eligibility."
        ),
        Scope.WEBHOOKS_MANAGE: "Set up and change webhooks.",
    }
)


# The only scopes a token issued for a player may hold (#75). Never a
# write or webhook scope.
LINKING_SCOPES: frozenset[Scope] = frozenset(
    {Scope.PROFILE_READ, Scope.RATINGS_READ, Scope.ELIGIBILITY_READ}
)

# What the player sees on the consent screen, for each linking scope.
CONSENT_DESCRIPTIONS: Mapping[Scope, str] = MappingProxyType(
    {
        Scope.PROFILE_READ: (
            "See your OPEN player ID and the link to your OPEN profile."
        ),
        # Linking an app is what lets its sites show the card (ADR 0149).
        Scope.RATINGS_READ: (
            "See OPEN ratings, yours included, and show your rating card on the "
            "websites it registered with OPEN."
        ),
        Scope.ELIGIBILITY_READ: (
            "See your OPEN player ID, age, and gender, to check which events "
            "you can enter, whatever your OPEN privacy settings say."
        ),
    }
)

# django-oauth-toolkit's AbstractApplication.CLIENT_CONFIDENTIAL. This
# module imports no models, so the value is repeated here.
_CONFIDENTIAL = "confidential"


class ScopeSet(TextChoices):
    """The named set of scopes an approved application may hold."""

    NONE = "", "No scopes"
    READ_ONLY = "read_only", "Read only"
    RESULTS_ONLY = "results_only", "Results only"
    SUBMITTER = "submitter", "Submitter"


SCOPE_SETS: Mapping[ScopeSet, frozenset[Scope]] = MappingProxyType(
    {
        ScopeSet.READ_ONLY: frozenset({Scope.RATINGS_READ, Scope.WEBHOOKS_MANAGE}),
        ScopeSet.RESULTS_ONLY: frozenset({Scope.MATCHES_READ, Scope.MATCHES_WRITE}),
        # Named one by one, never ``frozenset(Scope)``: a new scope must not
        # reach every approved submitter application without a review (#678).
        ScopeSet.SUBMITTER: frozenset(
            {
                Scope.MATCHES_READ,
                Scope.MATCHES_WRITE,
                Scope.RATINGS_READ,
                Scope.PROFILE_READ,
                Scope.ELIGIBILITY_READ,
                Scope.WEBHOOKS_MANAGE,
            }
        ),
    }
)

# The sets an application may ask for or hold, in the order people see
# them: every one but no scopes.
GRANTED_SCOPE_SETS: tuple[ScopeSet, ...] = tuple(SCOPE_SETS)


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


def linking_scopes_for(application: "PartnerApplication | None") -> frozenset[Scope]:
    """The scopes a token ``application`` holds for a player may hold now.

    ``LINKING_SCOPES`` while the application is approved (``is_approved``:
    not suspended or revoked either), linking-approved, and a confidential
    client. None otherwise, and for no application.
    """
    if (
        application is None
        or not application.is_approved
        or application.linking_approved_at is None
        or application.client_type != _CONFIDENTIAL
    ):
        return frozenset()
    return LINKING_SCOPES
