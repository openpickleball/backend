"""The rating change email shows shown ratings (#863, ADR 0170).

Each number goes by its own row's set. A real change that can't be seen at
two decimals sends no email, as before. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.core import mail
from django.core.cache import cache

from apps.players.models import Player
from apps.ratings.tests.notices import replayed, run_notices, verified_player

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The email budget's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def _rated(player: Player, *ratings: float) -> None:
    """Replays of set v2, each the first to rate one more match."""
    for number, rating in enumerate(ratings, start=1):
        replayed(
            player,
            rating,
            matches_played=number,
            provenance={"params_version": "v2"},
        )


def _body() -> str:
    [message] = mail.outbox
    assert isinstance(message, mail.EmailMultiAlternatives)
    assert "1.98" not in str(message.message())
    return str(message.body)


def test_a_first_rating_below_2_is_shown() -> None:
    _rated(verified_player(), 1.98)
    run_notices()
    assert "First rating: 2.18" in _body()


def test_both_numbers_are_the_shown_ones() -> None:
    player = verified_player()
    _rated(player, 1.98)
    run_notices()
    mail.outbox.clear()
    cache.clear()
    player.rating_notice.sent_on = None
    player.rating_notice.save(update_fields=["sent_on"])

    replayed(player, 2.03, matches_played=2, provenance={"params_version": "v2"})
    run_notices()
    assert "2.18 to 2.20" in _body()


def test_a_change_nobody_can_see_sends_no_email() -> None:
    player = verified_player()
    _rated(player, 1.5)
    run_notices()
    mail.outbox.clear()
    player.rating_notice.sent_on = None
    player.rating_notice.save(update_fields=["sent_on"])

    replayed(player, 1.52, matches_played=2, provenance={"params_version": "v2"})
    run_notices()
    assert mail.outbox == []


def test_a_rating_of_another_parameter_set_is_not_shown_beside_the_new_one() -> None:
    """A change waits for its email while a recompute moves every rating to
    another set. The two numbers would be in different units (ADR 0178)."""
    player = verified_player()
    old = {"params_version": "v1", "parameter_fingerprint": "a" * 16}
    new = {"params_version": "v2", "parameter_fingerprint": "b" * 16}
    replayed(player, 3.5, matches_played=1, provenance=old)
    run_notices()
    mail.outbox.clear()
    player.rating_notice.sent_on = None
    player.rating_notice.save(update_fields=["sent_on"])

    replayed(player, 3.6, matches_played=2, provenance=old)
    replayed(player, 3.12, matches_played=2, provenance=new)
    run_notices()

    body = _body()
    assert "Now 3.12" in body
    assert "3.50" not in body
