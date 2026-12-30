"""The rating lookup's cache (issue #54, ADR 0108).

A second lookup is served from the cache, a committed rating change,
removal, privacy change, or Account deletion clears the player's cached
answers, a read that saw old rows before a change committed never puts
them back, and one viewer class's answer never reaches another. Made-up
data only.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings import cache as ratings_cache
from apps.ratings.cache import (
    cached_schema,
    invalidate_on_commit,
    invalidate_scope,
    player_scope,
)
from apps.ratings.models import RatingChangeKind, RatingState
from apps.ratings.services import _remove_rating, apply_rating, record_replay
from apps.ratings.tests.factories import make_state, rating_summary, replay_provenance

pytestmark = pytest.mark.django_db

CaptureOnCommit = Callable[..., Any]
STATE_TABLE = RatingState._meta.db_table
AS_OF = date(2026, 3, 31)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def player() -> Player:
    made: Player = PlayerFactory.create()
    return made


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def own_client(player: Player) -> Client:
    return signed_in(player.account)


def lookup(client: Client, code: str, **params: str) -> Any:
    return client.get(f"/api/v1/players/{code}/ratings", params)


def read_states(client: Client, code: str) -> tuple[dict[str, Any], int]:
    """The lookup's JSON and how many queries read rating states."""
    with CaptureQueriesContext(connection) as queries:
        response = lookup(client, code)
    assert response.status_code == 200
    reads = sum(STATE_TABLE in query["sql"] for query in queries.captured_queries)
    return response.json(), reads


def replay_apply(player: Player, **overrides: Any) -> None:
    replay = record_replay(replay_provenance())
    summary = rating_summary(player, calculated_as_of=AS_OF, **overrides)
    apply_rating(
        player=player, summary=summary, kind=RatingChangeKind.REPLAY, replay=replay
    )


# Hits


def test_a_second_lookup_is_served_from_the_cache(player: Player) -> None:
    make_state(player)
    client = signed_in(UserFactory.create())

    first, first_reads = read_states(client, player.public_code)
    second, second_reads = read_states(client, player.public_code)

    assert first_reads == 1
    assert second_reads == 0
    assert second == first


def test_a_hit_answers_byte_for_byte_like_a_miss(player: Player) -> None:
    make_state(player)
    make_state(player, rating_format=RatingFormat.SINGLES, rating=4.123456789)
    client = own_client(player)

    miss = lookup(client, player.public_code)
    hit = lookup(client, player.public_code)

    assert miss.content == hit.content


def test_another_viewer_of_the_same_class_shares_the_entry(player: Player) -> None:
    make_state(player)
    read_states(signed_in(UserFactory.create()), player.public_code)

    _, reads = read_states(signed_in(UserFactory.create()), player.public_code)

    assert reads == 0


# Invalidation after commit


def test_a_committed_rating_change_is_read_on_the_next_lookup(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    client = signed_in(UserFactory.create())
    with django_capture_on_commit_callbacks(execute=True):
        replay_apply(player, rating=3.5)
    before, _ = read_states(client, player.public_code)

    with django_capture_on_commit_callbacks(execute=True):
        replay_apply(player, rating=4.25)
    after, reads = read_states(client, player.public_code)

    assert before["ratings"]["doubles"]["rating"] == 3.5
    assert after["ratings"]["doubles"]["rating"] == 4.25
    assert reads == 1


def test_the_cache_is_cleared_only_after_the_change_commits(player: Player) -> None:
    client = signed_in(UserFactory.create())
    make_state(player)
    read_states(client, player.public_code)

    # The test transaction never commits, so no callback runs: the change
    # is not cleared before it is visible to other connections.
    replay_apply(player, rating=4.25)
    _, reads = read_states(client, player.public_code)

    assert reads == 0


def test_a_removed_rating_is_gone_from_the_next_lookup(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    client = signed_in(UserFactory.create())
    state = make_state(player)
    before, _ = read_states(client, player.public_code)

    with django_capture_on_commit_callbacks(execute=True):
        _remove_rating(
            player=player, state=state, replay=record_replay(replay_provenance())
        )
    after, _ = read_states(client, player.public_code)

    assert "doubles" in before["ratings"]
    assert after["ratings"] == {}


def test_an_unchanged_apply_clears_nothing(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        replay_apply(player)
    client = signed_in(UserFactory.create())
    read_states(client, player.public_code)

    with django_capture_on_commit_callbacks() as callbacks:
        replay_apply(player)

    assert callbacks == []


def test_a_privacy_change_clears_the_players_entries(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    player.privacy.stats_visibility = Visibility.SIGNED_IN
    player.privacy.save()
    make_state(player)
    client = signed_in(UserFactory.create())
    read_states(client, player.public_code)

    with django_capture_on_commit_callbacks(execute=True):
        update_privacy(
            player=player,
            actor=player.account,
            changes={"stats_visibility": Visibility.PRIVATE},
        )
    _, reads = read_states(client, player.public_code)

    assert reads == 1


def test_account_deletion_clears_the_players_entries(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    make_state(player)
    read_states(own_client(player), player.public_code)
    scope = player_scope(player.public_code)
    token_key = ratings_cache._generation_key(scope)
    assert cache.get(token_key) is not None

    with django_capture_on_commit_callbacks(execute=True):
        delete_account(player.account, actor=player.account)

    assert cache.get(token_key) is None


# Viewer classes


def test_the_players_own_answer_never_reaches_another_account(
    player: Player,
) -> None:
    player.privacy.gender_division_visibility = Visibility.PRIVATE
    player.privacy.save()
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    make_state(player, rating_format=RatingFormat.DOUBLES)
    own, _ = read_states(own_client(player), player.public_code)

    other, _ = read_states(signed_in(UserFactory.create()), player.public_code)

    assert set(own["ratings"]) == {"doubles", "mixed_doubles"}
    assert set(other["ratings"]) == {"doubles"}


def test_the_division_shown_answer_keeps_category_counts_hidden(
    player: Player,
) -> None:
    player.privacy.gender_division_visibility = Visibility.SIGNED_IN
    player.privacy.save()
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    own, _ = read_states(own_client(player), player.public_code)

    other, _ = read_states(signed_in(UserFactory.create()), player.public_code)

    assert own["ratings"]["mixed_doubles"]["matches_played"] is not None
    assert other["ratings"]["mixed_doubles"]["matches_played"] is None


def test_a_hidden_division_answer_never_reaches_a_viewer_it_is_shown_to(
    player: Player, django_capture_on_commit_callbacks: CaptureOnCommit
) -> None:
    player.privacy.gender_division_visibility = Visibility.PRIVATE
    player.privacy.save()
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    viewer = signed_in(UserFactory.create())
    hidden, _ = read_states(viewer, player.public_code)

    with django_capture_on_commit_callbacks(execute=True):
        update_privacy(
            player=player,
            actor=player.account,
            changes={"gender_division_visibility": Visibility.SIGNED_IN},
        )
    shown, _ = read_states(viewer, player.public_code)

    assert hidden["ratings"] == {}
    assert set(shown["ratings"]) == {"mixed_doubles"}


def test_a_narrowed_division_is_hidden_even_before_the_clear(player: Player) -> None:
    player.privacy.gender_division_visibility = Visibility.SIGNED_IN
    player.privacy.save()
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    viewer = signed_in(UserFactory.create())
    shown, _ = read_states(viewer, player.public_code)

    # No on_commit callback runs: the viewer class is decided live.
    update_privacy(
        player=player,
        actor=player.account,
        changes={"gender_division_visibility": Visibility.PRIVATE},
    )
    hidden, _ = read_states(viewer, player.public_code)

    assert set(shown["ratings"]) == {"mixed_doubles"}
    assert hidden["ratings"] == {}


def test_a_preview_never_gets_the_players_own_entry(player: Player) -> None:
    player.privacy.gender_division_visibility = Visibility.PRIVATE
    player.privacy.save()
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    client = own_client(player)
    own, _ = read_states(client, player.public_code)

    preview = lookup(client, player.public_code, view_as="signed_in")

    assert set(own["ratings"]) == {"mixed_doubles"}
    assert preview.json()["ratings"] == {}


def test_an_inactive_players_cached_answer_is_never_served(player: Player) -> None:
    make_state(player)
    viewer = signed_in(UserFactory.create())
    read_states(viewer, player.public_code)

    player.account.is_active = False
    player.account.save()

    assert lookup(viewer, player.public_code).status_code == 404


def test_the_profile_url_comes_from_settings_on_a_hit(
    player: Player, settings: Any
) -> None:
    make_state(player)
    client = own_client(player)
    lookup(client, player.public_code)

    settings.OPEN_PUBLIC_PROFILE_URL = "https://players.example.org/changed/"
    answer, reads = read_states(client, player.public_code)

    assert reads == 0
    assert answer["profile_url"] == (
        f"https://players.example.org/changed/{player.public_code}"
    )


# The helper


class Answer(BaseModel):
    value: int


def test_a_read_that_saw_old_rows_never_stores_them_for_later_readers() -> None:
    scope = player_scope("made-up")

    def stale_build() -> Answer:
        # The change commits and clears while this read is in flight.
        invalidate_scope(scope)
        return Answer(value=1)

    first = cached_schema(
        namespace="test", scopes=(scope,), variant="v", schema=Answer, build=stale_build
    )
    second = cached_schema(
        namespace="test",
        scopes=(scope,),
        variant="v",
        schema=Answer,
        build=lambda: Answer(value=2),
    )

    assert first.value == 1
    assert second.value == 2


def test_a_key_depends_on_every_scope() -> None:
    scopes = (player_scope("made-up"), "everyone")
    cached_schema(
        namespace="test",
        scopes=scopes,
        variant="v",
        schema=Answer,
        build=lambda: Answer(value=1),
    )

    invalidate_scope("everyone")
    again = cached_schema(
        namespace="test",
        scopes=scopes,
        variant="v",
        schema=Answer,
        build=lambda: Answer(value=2),
    )

    assert again.value == 2


def test_variants_never_share_an_entry() -> None:
    scopes = (player_scope("made-up"),)
    cached_schema(
        namespace="test",
        scopes=scopes,
        variant="a",
        schema=Answer,
        build=lambda: Answer(value=1),
    )

    other = cached_schema(
        namespace="test",
        scopes=scopes,
        variant="b",
        schema=Answer,
        build=lambda: Answer(value=2),
    )

    assert other.value == 2


def test_an_entry_that_no_longer_validates_is_a_miss() -> None:
    scopes = (player_scope("made-up"),)
    cached_schema(
        namespace="test",
        scopes=scopes,
        variant="v",
        schema=Answer,
        build=lambda: Answer(value=1),
    )

    class Wider(BaseModel):
        value: int
        extra: str

    answer = cached_schema(
        namespace="test",
        scopes=scopes,
        variant="v",
        schema=Wider,
        build=lambda: Wider(value=2, extra="new"),
    )

    assert answer == Wider(value=2, extra="new")


def test_a_cache_error_while_clearing_is_logged_by_class_and_swallowed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    ran: list[str] = []

    def refuse(key: str) -> None:
        raise RedisConnectionError("made-up secret text")

    monkeypatch.setattr(cache, "delete", refuse)
    with (
        caplog.at_level(logging.WARNING, logger="apps.ratings.cache"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        invalidate_on_commit(player_scope("made-up"))
        invalidate_on_commit(player_scope("made-up-too"))
        transaction.on_commit(lambda: ran.append("next"))

    assert ran == ["next"]
    assert "ConnectionError" in caplog.text
    assert "made-up secret text" not in caplog.text


@pytest.mark.parametrize(
    ("namespace", "variant", "scopes"),
    [
        ("a:b", "v", ("player:made-up",)),
        ("test", "a=b", ("player:made-up",)),
        ("test", "", ("player:made-up",)),
        ("test", "v", ("player=made-up",)),
        ("test", "v", ()),
    ],
)
def test_a_key_part_that_could_collide_is_refused(
    namespace: str, variant: str, scopes: tuple[str, ...]
) -> None:
    with pytest.raises(ValueError, match="must not"):
        cached_schema(
            namespace=namespace,
            scopes=scopes,
            variant=variant,
            schema=Answer,
            build=lambda: Answer(value=1),
        )


def test_the_key_version_moved_when_the_answer_gained_the_reliability_level() -> None:
    # Issue #488 added reliability_level to every rating, so entries cached
    # under version 1 lack it and must never be read after the deploy.
    # Issue #57 then added the percentile, which moved it again.
    assert ratings_cache.KEY_VERSION >= 2


def test_the_key_version_moved_when_the_lookup_gained_the_percentile() -> None:
    # Issue #57 added percentile to the lookup's ratings, so entries cached
    # under version 2 lack it and must never be read after the deploy.
    assert ratings_cache.KEY_VERSION >= 3


def test_the_key_version_moved_when_the_lookup_lost_the_imported_reliability() -> None:
    # Issue #746 removed imported_reliability from the lookup's ratings, so
    # entries cached under version 3 still hold it and must never be read
    # after the deploy.
    assert ratings_cache.KEY_VERSION >= 4


def test_the_key_version_moved_when_the_community_charts_gained_the_spread() -> None:
    # Issue #723 added rating_format and the band ends to the community
    # charts, so entries cached under version 4 lack them and must never be
    # read after the deploy.
    assert ratings_cache.KEY_VERSION >= 5


def test_the_key_version_moved_when_the_community_charts_gained_the_details() -> None:
    # Issue #733 added the note, the size, the median, and the middle half to
    # the community charts, so entries cached under version 5 lack them and
    # must never be read after the deploy.
    assert ratings_cache.KEY_VERSION >= 6


def test_the_key_version_moved_when_the_lookup_gained_the_reliability_path() -> None:
    # Issue #567 added reliability_path to the lookup's items, so entries cached
    # under version 6 lack it and must never be read after the deploy.
    assert ratings_cache.KEY_VERSION >= 7


def test_the_key_version_moved_when_ratings_were_sent_as_shown() -> None:
    # Issue #863 sends a rating as its shown rating, so entries cached under
    # version 7 can hold a real one and must never be read after the deploy.
    assert ratings_cache.KEY_VERSION == 8
