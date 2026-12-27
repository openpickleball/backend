"""The estimate of their own rating a player may give at sign-up (#862).

Stored on the sign-up holds and the Player with the time of sign-up, given
once and only removable after that, and dropped alone when a held copy is
bad. Made-up data only.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.players.estimate import (
    DECIMALS_MESSAGE,
    NUMBER_MESSAGE,
    REMOVE_ONLY_MESSAGE,
)
from apps.players.models import Player, SignupHold
from apps.players.services import NotOwnPlayer, update_profile
from apps.players.signup import (
    SIGNUP_DETAILS_SESSION_KEY,
    SignupDetails,
    details_from_signup_form,
    hold_signup_details,
    peek_signup_details,
    store_signup_hold,
    stored_signup_details,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ESTIMATE = Decimal("3.25")


def _form_data(**fields: Any) -> dict[str, Any]:
    return {
        "birth_year": 1988,
        "birth_month": 4,
        "gender_division": "mens",
        "first_name": "Made",
        "last_name": "Upguess",
        "city": "",
        "region": "",
        "estimated_rating": None,
        **fields,
    }


# The Player


def test_a_player_has_no_estimate_by_default() -> None:
    player = PlayerFactory.create()

    assert player.estimated_rating is None
    assert player.estimated_rating_given_at is None


def test_an_estimate_is_stored_with_the_time_given() -> None:
    given_at = timezone.now() - timedelta(days=2)

    created = PlayerFactory.create(
        estimated_rating=ESTIMATE, estimated_rating_given_at=given_at
    )

    player = Player.objects.get(pk=created.pk)
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at == given_at


def test_an_estimate_without_a_time_gets_the_time_of_the_create() -> None:
    before = timezone.now()

    player = PlayerFactory.create(estimated_rating=ESTIMATE)

    assert player.estimated_rating_given_at is not None
    assert before <= player.estimated_rating_given_at <= timezone.now()


def test_a_time_without_an_estimate_is_dropped() -> None:
    player = PlayerFactory.create(estimated_rating_given_at=timezone.now())

    assert player.estimated_rating_given_at is None


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (Decimal("1.99"), NUMBER_MESSAGE),
        (Decimal("8.01"), NUMBER_MESSAGE),
        (Decimal("123.45"), NUMBER_MESSAGE),
        (Decimal("3.333"), DECIMALS_MESSAGE),
        ("not a number", NUMBER_MESSAGE),
    ],
)
def test_create_player_refuses_a_bad_estimate_with_fixed_text(
    value: Any, message: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        PlayerFactory.create(estimated_rating=value)

    assert set(caught.value.message_dict) == {"estimated_rating"}
    assert set(caught.value.message_dict["estimated_rating"]) <= {
        message,
        NUMBER_MESSAGE,
        DECIMALS_MESSAGE,
    }
    assert message in caught.value.message_dict["estimated_rating"]
    assert not Player.objects.exists()


# Removing it


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.order_by("pk"))


def _stored(player: Player) -> tuple[Decimal | None, datetime | None]:
    kept = Player.objects.get(pk=player.pk)
    return kept.estimated_rating, kept.estimated_rating_given_at


def test_the_player_removes_their_estimate_with_its_time() -> None:
    player = PlayerFactory.create(estimated_rating=ESTIMATE)

    update_profile(
        player=player, actor=player.account, changes={"estimated_rating": None}
    )

    assert _stored(player) == (None, None)
    assert player.estimated_rating is None
    assert player.estimated_rating_given_at is None
    [event] = _events()
    assert event.action == AuditAction.PLAYER_PROFILE_CHANGE
    assert event.actor_user_id == player.account_id
    assert event.before is None
    # The name only, never the value or the time (ADR 0009).
    assert event.after == {"changed_fields": ["estimated_rating"]}


def test_removing_nothing_changes_and_records_nothing() -> None:
    player = PlayerFactory.create()

    update_profile(
        player=player, actor=player.account, changes={"estimated_rating": None}
    )

    assert _stored(player) == (None, None)
    assert _events() == []


@pytest.mark.parametrize("stored", [None, ESTIMATE])
@pytest.mark.parametrize("value", [ESTIMATE, Decimal("4.00"), "", "4", 4, False])
def test_a_profile_change_never_sets_an_estimate(
    stored: Decimal | None, value: object
) -> None:
    player = PlayerFactory.create(estimated_rating=stored, city="Lakeview")
    before = _stored(player)

    with pytest.raises(ValidationError) as caught:
        update_profile(
            player=player,
            actor=player.account,
            changes={"estimated_rating": value, "city": "Hillcrest"},
        )

    assert caught.value.message_dict == {"estimated_rating": [REMOVE_ONLY_MESSAGE]}
    assert caught.value.error_dict["estimated_rating"][0].code == "set_once"
    assert _stored(player) == before
    assert Player.objects.get(pk=player.pk).city == "Lakeview"
    assert _events() == []


def test_a_profile_change_does_not_know_the_time() -> None:
    player = PlayerFactory.create(estimated_rating=ESTIMATE)

    with pytest.raises(ValueError, match="Not a field that can be changed"):
        update_profile(
            player=player,
            actor=player.account,
            changes={"estimated_rating_given_at": None},
        )


@pytest.mark.parametrize("who", ["another player", "nobody", "own, inactive"])
def test_only_the_players_own_active_account_removes_it(who: str) -> None:
    player = PlayerFactory.create(estimated_rating=ESTIMATE)
    actor = {
        "another player": PlayerFactory.create().account,
        "nobody": None,
        "own, inactive": player.account,
    }[who]
    if who == "own, inactive":
        # Only the stored row is inactive: the check reads it.
        get_user_model().objects.filter(pk=player.account_id).update(is_active=False)

    with pytest.raises(NotOwnPlayer):
        update_profile(player=player, actor=actor, changes={"estimated_rating": None})

    assert _stored(player)[0] == ESTIMATE
    assert _events() == []


# The database


@pytest.mark.parametrize(
    "values",
    [
        {"estimated_rating": Decimal("1.99")},
        {"estimated_rating": Decimal("8.01")},
        {"estimated_rating": None},
        {"estimated_rating_given_at": None},
    ],
    ids=["below", "above", "time alone", "estimate alone"],
)
def test_the_database_refuses_a_bad_player_row(values: dict[str, Any]) -> None:
    player = PlayerFactory.create(estimated_rating=ESTIMATE)

    with pytest.raises(IntegrityError), transaction.atomic():
        Player.objects.filter(pk=player.pk).update(**values)


@pytest.mark.parametrize("value", [Decimal("1.99"), Decimal("8.01")])
def test_the_database_refuses_a_bad_hold_row(value: Decimal) -> None:
    details = details_from_signup_form(_form_data(estimated_rating=ESTIMATE))
    hold = store_signup_hold(UserFactory.create(), details)

    with pytest.raises(IntegrityError), transaction.atomic():
        SignupHold.objects.filter(pk=hold.pk).update(estimated_rating=value)


# The sign-up holds


def test_the_form_details_hold_the_estimate_and_the_time_of_signup() -> None:
    before = timezone.now()

    details = details_from_signup_form(_form_data(estimated_rating=ESTIMATE))

    assert details.first_name == "Made"
    assert details.estimated_rating == ESTIMATE
    assert details.estimated_rating_given_at is not None
    assert before <= details.estimated_rating_given_at <= timezone.now()


def test_the_form_details_without_an_estimate_hold_no_time() -> None:
    details = details_from_signup_form(_form_data())

    assert details.estimated_rating is None
    assert details.estimated_rating_given_at is None


def test_the_row_gives_the_estimate_with_its_own_time() -> None:
    account = UserFactory.create()
    details = details_from_signup_form(_form_data(estimated_rating=ESTIMATE))
    hold = store_signup_hold(account, details)

    stored = stored_signup_details(account)

    assert stored is not None
    assert stored.estimated_rating == ESTIMATE
    assert stored.estimated_rating_given_at == hold.created_at


def test_a_row_without_an_estimate_gives_no_time() -> None:
    account = UserFactory.create()
    store_signup_hold(account, details_from_signup_form(_form_data()))

    stored = stored_signup_details(account)

    assert stored is not None
    assert stored.estimated_rating is None
    assert stored.estimated_rating_given_at is None


def _held(estimate: Decimal | None) -> tuple[SessionBase, Any, SignupDetails]:
    session, account = SessionStore(), UserFactory.create()
    details = details_from_signup_form(_form_data(estimated_rating=estimate))
    hold_signup_details(session, account, details)
    return session, account, details


def test_the_session_hold_keeps_the_estimate_and_its_time() -> None:
    session, account, details = _held(ESTIMATE)
    session.save()
    loaded = SessionStore(session_key=session.session_key)

    assert peek_signup_details(loaded, account) == details


def test_the_session_hold_names_no_estimate_when_none_was_given() -> None:
    session, account, details = _held(None)

    held = session[SIGNUP_DETAILS_SESSION_KEY]
    assert not any(key.startswith("estimated_rating") for key in held)
    assert peek_signup_details(session, account) == details


@pytest.mark.parametrize(
    "changes",
    [
        {"estimated_rating": None},
        {"estimated_rating": "9.00"},
        {"estimated_rating": "abc"},
        {"estimated_rating": ["3.25"]},
        {"estimated_rating_given_at": None},
        {"estimated_rating_given_at": "yesterday"},
        {"estimated_rating_given_at": 5},
        # No time zone.
        {"estimated_rating_given_at": "2026-01-02T03:04:05"},
    ],
)
def test_a_bad_held_estimate_or_time_drops_only_the_estimate(
    changes: dict[str, object],
) -> None:
    session, account, _ = _held(ESTIMATE)
    session[SIGNUP_DETAILS_SESSION_KEY] |= changes

    details = peek_signup_details(session, account)

    assert details is not None
    assert details.first_name == "Made"
    assert details.estimated_rating is None
    assert details.estimated_rating_given_at is None


@pytest.mark.parametrize("key", ["estimated_rating", "estimated_rating_given_at"])
def test_a_missing_held_estimate_or_time_drops_only_the_estimate(key: str) -> None:
    session, account, _ = _held(ESTIMATE)
    del session[SIGNUP_DETAILS_SESSION_KEY][key]

    details = peek_signup_details(session, account)

    assert details is not None
    assert details.estimated_rating is None
    assert details.estimated_rating_given_at is None
