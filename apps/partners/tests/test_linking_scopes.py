"""The linking scopes of Log in with OPEN (issue #75).

An authorization code token holds only ``LINKING_SCOPES``, and only while
its application is approved, linking-approved, and confidential
(``linking_scopes_for``). The linking scopes come from the linking
approval, not the Scope Set, so a read-only platform can link. Each has a
plain-language description for the consent screen.
"""

from types import SimpleNamespace

import pytest
from django.utils import timezone

from apps.partners.scopes import (
    ASSISTANT_SCOPES,
    CONSENT_DESCRIPTIONS,
    LINKING_SCOPES,
    SCOPE_DESCRIPTIONS,
    SCOPE_SETS,
    Scope,
    ScopeSet,
    linking_scopes_for,
    scopes_for,
)


def _application(
    *,
    approved: bool = True,
    linking: bool = True,
    client_type: str = "confidential",
    scope_set: str = ScopeSet.NONE,
    suspended: bool = False,
    revoked: bool = False,
    is_assistant: bool = False,
) -> SimpleNamespace:
    now = timezone.now()
    return SimpleNamespace(
        approved_at=now if approved else None,
        suspended_at=now if suspended else None,
        revoked_at=now if revoked else None,
        linking_approved_at=now if linking else None,
        client_type=client_type,
        scope_set=scope_set,
        is_assistant=is_assistant,
        is_approved=approved and not suspended and not revoked,
    )


def test_the_linking_scopes_are_the_three_player_reads() -> None:
    assert {
        Scope.PROFILE_READ,
        Scope.RATINGS_READ,
        Scope.ELIGIBILITY_READ,
    } == LINKING_SCOPES


def test_the_consent_text_for_eligibility_names_what_is_shared_and_why() -> None:
    assert CONSENT_DESCRIPTIONS[Scope.ELIGIBILITY_READ] == (
        "See your OPEN player ID, age, and gender, to check which events "
        "you can enter, whatever your OPEN privacy settings say."
    )


def test_the_consent_text_for_ratings_names_the_card() -> None:
    # ADR 0149: linking an app is what lets its sites show the card.
    assert CONSENT_DESCRIPTIONS[Scope.RATINGS_READ] == (
        "See OPEN ratings, yours included, and show your rating card on the "
        "websites it registered with OPEN."
    )


def test_no_other_consent_text_mentions_age_or_division() -> None:
    for scope, description in CONSENT_DESCRIPTIONS.items():
        if scope != Scope.ELIGIBILITY_READ:
            assert " age" not in description
            assert "division" not in description
            assert "gender" not in description


def test_no_write_or_webhook_scope_is_a_linking_scope() -> None:
    assert not {Scope.MATCHES_READ, Scope.MATCHES_WRITE, Scope.WEBHOOKS_MANAGE} & (
        LINKING_SCOPES
    )


def test_every_scope_a_player_may_grant_has_a_consent_description() -> None:
    assert set(CONSENT_DESCRIPTIONS) == LINKING_SCOPES | ASSISTANT_SCOPES
    for description in CONSENT_DESCRIPTIONS.values():
        assert description.strip()
        assert description.endswith(".")
        assert "\u2014" not in description


def test_a_linking_approved_confidential_application_holds_the_linking_scopes() -> None:
    assert linking_scopes_for(_application()) == LINKING_SCOPES  # type: ignore[arg-type]


def test_a_read_only_platform_can_link() -> None:
    application = _application(scope_set=ScopeSet.READ_ONLY)

    assert Scope.PROFILE_READ not in scopes_for(application)  # type: ignore[arg-type]
    assert linking_scopes_for(application) == LINKING_SCOPES  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "values",
    [
        {"approved": False, "linking": False},
        {"linking": False},
        {"suspended": True},
        {"revoked": True, "approved": False, "linking": False},
        {"client_type": "public"},
        {"client_type": ""},
    ],
)
def test_otherwise_it_holds_no_linking_scope(values: dict[str, object]) -> None:
    application = _application(**values)  # type: ignore[arg-type]

    assert linking_scopes_for(application) == frozenset()  # type: ignore[arg-type]


def test_no_application_holds_no_linking_scope() -> None:
    assert linking_scopes_for(None) == frozenset()


# An AI assistant (issue #942, ADR 0159): players:read, and nothing else.


def test_an_assistant_may_hold_players_read_only() -> None:
    assert {Scope.PLAYERS_READ} == ASSISTANT_SCOPES
    assert not ASSISTANT_SCOPES & LINKING_SCOPES


def test_the_text_for_players_read() -> None:
    assert SCOPE_DESCRIPTIONS[Scope.PLAYERS_READ] == (
        "Read OPEN as the signed-in player sees it: players, ratings, matches, "
        "stats, rankings, clubs, events, and match predictions."
    )
    assert CONSENT_DESCRIPTIONS[Scope.PLAYERS_READ] == (
        "Read OPEN as you see it when you are signed in: players, ratings, "
        "matches, stats, rankings, clubs, events, and match predictions."
    )


def test_no_scope_set_names_players_read() -> None:
    for scopes in SCOPE_SETS.values():
        assert Scope.PLAYERS_READ not in scopes


def test_an_approved_assistant_holds_the_assistant_scopes() -> None:
    application = _application(is_assistant=True, client_type="public")

    assert linking_scopes_for(application) == ASSISTANT_SCOPES  # type: ignore[arg-type]


@pytest.mark.parametrize("scope_set", [ScopeSet.NONE, *SCOPE_SETS])
def test_an_assistant_never_holds_a_scope_set(scope_set: ScopeSet) -> None:
    application = _application(
        is_assistant=True, client_type="public", scope_set=scope_set
    )

    assert scopes_for(application) == frozenset()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "values",
    [
        {"approved": False, "linking": False},
        {"linking": False},
        {"suspended": True},
        {"revoked": True, "approved": False, "linking": False},
        {"client_type": "confidential"},
        {"client_type": ""},
    ],
)
def test_otherwise_an_assistant_holds_nothing(values: dict[str, object]) -> None:
    application = _application(
        **{"client_type": "public", "is_assistant": True, **values}  # type: ignore[arg-type]
    )

    assert linking_scopes_for(application) == frozenset()  # type: ignore[arg-type]
