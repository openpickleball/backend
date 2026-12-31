"""The scope list, its descriptions, and the named Scope Sets (issue #28).

``OAUTH2_PROVIDER["SCOPES"]`` is built from ``Scope``, so the token
endpoint and ``PartnerAuth`` share one list. An application holds the
scopes of its Scope Set only while approved, and none otherwise.
"""

from types import SimpleNamespace

import pytest
from django.conf import settings
from django.utils import timezone

from apps.partners.scopes import (
    GRANTED_SCOPE_SETS,
    SCOPE_DESCRIPTIONS,
    SCOPE_SETS,
    Scope,
    ScopeSet,
    scopes_for,
)


def test_every_scope_has_a_plain_language_description() -> None:
    assert set(SCOPE_DESCRIPTIONS) == set(Scope)
    for description in SCOPE_DESCRIPTIONS.values():
        assert description.strip()
        assert description.endswith(".")


def test_the_settings_scopes_are_the_scope_names() -> None:
    scopes = settings.OAUTH2_PROVIDER["SCOPES"]

    assert scopes == {scope.value: SCOPE_DESCRIPTIONS[scope] for scope in Scope}
    assert all(type(name) is str for name in scopes)


def test_no_scope_is_given_by_default() -> None:
    assert settings.OAUTH2_PROVIDER["DEFAULT_SCOPES"] == []


def test_read_only_holds_ratings_read_and_webhooks_manage() -> None:
    assert SCOPE_SETS[ScopeSet.READ_ONLY] == {
        Scope.RATINGS_READ,
        Scope.WEBHOOKS_MANAGE,
    }


def test_results_only_holds_the_two_match_scopes() -> None:
    assert SCOPE_SETS[ScopeSet.RESULTS_ONLY] == {"matches:read", "matches:write"}


def test_neither_narrower_set_holds_the_other() -> None:
    """Every comparison of two sets must handle this pair (#678)."""
    read_only = SCOPE_SETS[ScopeSet.READ_ONLY]
    results_only = SCOPE_SETS[ScopeSet.RESULTS_ONLY]

    assert not read_only <= results_only
    assert not results_only <= read_only
    assert read_only < SCOPE_SETS[ScopeSet.SUBMITTER]
    assert results_only < SCOPE_SETS[ScopeSet.SUBMITTER]


def test_submitter_holds_exactly_the_scopes_it_names() -> None:
    """Literal names: a new scope joins submitter only by changing this
    list, which is a decision about every approved submitter (#678)."""
    assert SCOPE_SETS[ScopeSet.SUBMITTER] == {
        "matches:read",
        "matches:write",
        "ratings:read",
        "profile:read",
        "eligibility:read",
        "webhooks:manage",
    }


def test_every_named_scope_set_is_mapped() -> None:
    named = {scope_set for scope_set in ScopeSet if scope_set != ScopeSet.NONE}

    assert set(SCOPE_SETS) == named
    assert set(GRANTED_SCOPE_SETS) == named


def _application(*, approved: bool, scope_set: str) -> SimpleNamespace:
    return SimpleNamespace(
        approved_at=timezone.now() if approved else None,
        is_approved=approved,
        scope_set=scope_set,
        is_assistant=False,
    )


@pytest.mark.parametrize("scope_set", GRANTED_SCOPE_SETS)
def test_an_approved_application_holds_its_scope_set(scope_set: ScopeSet) -> None:
    application = _application(approved=True, scope_set=scope_set)

    assert scopes_for(application) == SCOPE_SETS[scope_set]  # type: ignore[arg-type]


@pytest.mark.parametrize("scope_set", GRANTED_SCOPE_SETS)
def test_an_unapproved_application_holds_nothing(scope_set: ScopeSet) -> None:
    application = _application(approved=False, scope_set=scope_set)

    assert scopes_for(application) == frozenset()  # type: ignore[arg-type]


@pytest.mark.parametrize("scope_set", ["", "admin", "SUBMITTER", None])
def test_an_empty_or_unknown_scope_set_holds_nothing(scope_set: str | None) -> None:
    application = _application(approved=True, scope_set=scope_set)  # type: ignore[arg-type]

    assert scopes_for(application) == frozenset()  # type: ignore[arg-type]


def test_no_application_holds_nothing() -> None:
    assert scopes_for(None) == frozenset()
