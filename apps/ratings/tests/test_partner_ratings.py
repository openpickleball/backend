"""Partner rating reads (#83): the batch lookup at /api/v1/partner/ratings,
and one player's ratings and rating history at /api/v1/partner/players/.

A Partner Application with ``ratings:read`` reads current ratings by OPEN
Code, or by its own platform player IDs for an Organizer it acts for. A
partner never sees more than a signed-in Account: a player's ratings and
history are shown when the partner sharing rule allows them (an active
Account and a birth year and month). A player aged 13 to 17 is shown like
an adult (ADR 0123), and the deprecated stored rating visibility values
are not read. Any other player is answered exactly like an unknown one.
Made-up data only.
"""

import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.matches.models import RatingFormat
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState
from apps.ratings.reliability import reliability_level
from apps.ratings.schemas import PartnerRatingResultOut, PartnerRatingsOut
from apps.ratings.stats import SHARED_KEYS
from apps.ratings.tests.factories import make_history, make_state

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

BATCH = "/api/v1/partner/ratings"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
ORGANIZER_MESSAGE = (
    "Name an organizer, by its OPEN Code, that owns or granted your application."
)


def _ratings_path(code: str) -> str:
    return f"/api/v1/partner/players/{code}/ratings"


def _history_path(code: str) -> str:
    return f"/api/v1/partner/players/{code}/rating-history"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The partner throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def _token(application: PartnerApplication, scope: str = Scope.RATINGS_READ) -> str:
    """A made-up access token for ``application`` with ``scope``."""
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _get(path: str, raw: str | None, **params: Any) -> "Response":
    headers = {} if raw is None else {"Authorization": f"Bearer {raw}"}
    return Client().get(path, params, headers=headers)


def _encoded(value: object) -> object:
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _rating_json(state: RatingState, *, play_detail: bool) -> dict[str, Any]:
    state.refresh_from_db()
    return {
        "rating": state.rating,
        "reliability": state.reliability,
        "reliability_level": reliability_level(
            state.reliability, established=state.established
        ),
        "imported_reliability": state.imported_reliability,
        "provisional": state.provisional,
        "established": state.established,
        "spec_version": state.spec_version,
        "demonstration": True,
        # A partner gets only the official ratings (ADR 0103).
        "official": True,
        "updated_at": _encoded(state.updated_at),
        "matches_played": state.matches_played if play_detail else None,
        "last_played": _encoded(state.last_played) if play_detail else None,
    }


def _not_found_item(
    *, player: str | None = None, platform_player_id: str | None = None
) -> dict[str, Any]:
    return {
        "player": player,
        "platform_player_id": platform_player_id,
        "found": False,
        "code": None,
        "profile_url": None,
        "ratings": {},
    }


def _member_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


@dataclass
class Scene:
    """A verified Organizer, a member who links players, a read-only
    application the Organizer granted, and an adult Player with ratings."""

    organizer: Organizer
    member: User
    application: PartnerApplication
    player: Player

    def token(self, scope: str = Scope.RATINGS_READ) -> str:
        return _token(self.application, scope)

    def link(
        self,
        player: Player,
        platform_player_id: str,
        *,
        organizer: Organizer | None = None,
        member: User | None = None,
        confirm: bool = True,
    ) -> None:
        """A link from ``platform_player_id`` to ``player``."""
        owner = organizer or self.organizer
        actor = member or self.member
        links.create_link(
            actor,
            owner.pk,
            client_id=self.application.client_id,
            platform_player_id=platform_player_id,
            player_code=player.public_code,
        )
        if confirm:
            links.confirm_link(
                actor,
                owner.pk,
                client_id=self.application.client_id,
                player_code=player.public_code,
                platform_player_id=platform_player_id,
            )


def make_scene() -> Scene:
    """A verified Organizer, its member, a read-only application it
    granted, and an adult Player with ratings in three formats."""
    organizer = verified_organizer()
    application = approved_application(ScopeSet.READ_ONLY)
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    player = PlayerFactory.create()
    make_state(player)
    make_state(
        player,
        rating_format=RatingFormat.SINGLES,
        rating=4.123456789,
        reliability=72.25,
        imported_reliability=55.5,
        established=True,
    )
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES, rating=3.9)
    return Scene(
        organizer=organizer,
        member=_member_of(organizer),
        application=application,
        player=player,
    )


@pytest.fixture
def scene() -> Scene:
    return make_scene()


def _expected_ratings(player: Player) -> dict[str, Any]:
    """The player's singles and doubles ratings: a partner never gets a
    doubles category, which would name the gender division."""
    return {
        state.rating_format: _rating_json(state, play_detail=True)
        for state in RatingState.objects.filter(
            player=player, rating_format__in=SHARED_KEYS
        )
    }


def _found_item(
    player: Player,
    *,
    sent: str | None = None,
    platform_player_id: str | None = None,
) -> dict[str, Any]:
    return {
        "player": sent,
        "platform_player_id": platform_player_id,
        "found": True,
        "code": player.public_code,
        "profile_url": f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}",
        "ratings": _expected_ratings(player),
    }


# Unavailable players: each is answered like an unknown one.


def _birth_removed() -> Player:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)
    return player


def _minor_birth_removed() -> Player:
    player = PlayerFactory.create(minor=True)
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)
    return player


def _inactive() -> Player:
    player = PlayerFactory.create()
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])
    return player


def _minor_inactive() -> Player:
    player = PlayerFactory.create(minor=True)
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])
    return player


def _hidden() -> Player:
    """A Player no partner may see: the birth year and month were removed."""
    return _birth_removed()


UNAVAILABLE = [
    _birth_removed,
    _minor_birth_removed,
    _inactive,
    _minor_inactive,
]


# Players shown like any adult (ADR 0123).


def _minor() -> Player:
    # A player aged 13 to 17 as created: the stored, deprecated rating
    # columns are private, and no longer read.
    return PlayerFactory.create(minor=True)


def _created_as_minor_now_adult() -> Player:
    # Created at 13 to 17, now 18 or older: the stored columns are still
    # private, and no longer read.
    player = PlayerFactory.create(minor=True)
    player.birth_year = 1990
    player.save(update_fields=["birth_year"])
    return player


def _stored_private() -> Player:
    # An adult whose stored, deprecated rating columns are private.
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).update(
        rating_visibility=Visibility.PRIVATE,
        rating_history_visibility=Visibility.PRIVATE,
    )
    return player


SHOWN_LIKE_AN_ADULT = [_minor, _created_as_minor_now_adult, _stored_private]


# GET /api/v1/partner/ratings by OPEN Code


def test_the_batch_answers_each_code_with_its_ratings(scene: Scene) -> None:
    response = _get(BATCH, scene.token(), player=[scene.player.public_code])

    assert response.status_code == 200
    assert response.json() == {
        "demonstration": True,
        "results": [_found_item(scene.player, sent=scene.player.public_code)],
    }


def test_a_category_rating_is_left_out_and_the_rest_keep_play_detail(
    scene: Scene,
) -> None:
    body = _get(BATCH, scene.token(), player=[scene.player.public_code]).json()

    ratings = body["results"][0]["ratings"]
    assert set(ratings) == {"singles", "doubles"}
    assert ratings["doubles"]["matches_played"] == 3


def test_every_rating_carries_its_reliability_and_labels(scene: Scene) -> None:
    body = _get(BATCH, scene.token(), player=[scene.player.public_code]).json()

    for rating in body["results"][0]["ratings"].values():
        for key in (
            "reliability",
            "reliability_level",
            "imported_reliability",
            "provisional",
            "established",
            "spec_version",
        ):
            assert key in rating
        assert rating["demonstration"] is True
    # Each level comes from its own rating's stored reliability and label.
    ratings = body["results"][0]["ratings"]
    assert ratings["singles"]["reliability_level"] == "reliable"
    assert ratings["doubles"]["reliability_level"] == "building"


def test_a_code_is_echoed_as_sent_and_found_in_any_case(scene: Scene) -> None:
    sent = scene.player.public_code.lower()

    body = _get(BATCH, scene.token(), player=[sent]).json()

    assert body["results"] == [_found_item(scene.player, sent=sent)]


def test_a_player_with_no_ratings_is_found_with_none(scene: Scene) -> None:
    unrated = PlayerFactory.create()

    body = _get(BATCH, scene.token(), player=[unrated.public_code]).json()

    (item,) = body["results"]
    assert item["found"] is True
    assert item["code"] == unrated.public_code
    assert item["ratings"] == {}


def test_unknown_and_malformed_codes_are_not_found(scene: Scene) -> None:
    unknown = generate(CodeType.PLAYER)

    body = _get(BATCH, scene.token(), player=[unknown, "not-a-code"]).json()

    assert body["results"] == [
        _not_found_item(player=unknown),
        _not_found_item(player="not-a-code"),
    ]


@pytest.mark.parametrize("make", UNAVAILABLE)
def test_an_unavailable_player_is_answered_like_an_unknown_one(
    scene: Scene, make: Any
) -> None:
    hidden = make()
    make_state(hidden)

    body = _get(BATCH, scene.token(), player=[hidden.public_code]).json()

    assert body["results"] == [_not_found_item(player=hidden.public_code)]


def test_results_keep_request_order_codes_first(scene: Scene) -> None:
    other = PlayerFactory.create()
    scene.link(other, "made-up-platform-1")
    unknown = generate(CodeType.PLAYER)

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-1"],
        player=[unknown, scene.player.public_code, scene.player.public_code],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [
        _not_found_item(player=unknown),
        _found_item(scene.player, sent=scene.player.public_code),
        _found_item(scene.player, sent=scene.player.public_code),
        _found_item(other, platform_player_id="made-up-platform-1"),
    ]


# By platform player ID


def test_a_confirmed_link_finds_its_player(scene: Scene) -> None:
    scene.link(scene.player, "made-up-platform-2")

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-2"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [
        _found_item(scene.player, platform_player_id="made-up-platform-2")
    ]


def test_an_owning_organizer_may_be_named() -> None:
    organizer = verified_organizer()
    application = approved_application(ScopeSet.READ_ONLY, organizer=organizer)
    scene = Scene(
        organizer=organizer,
        member=_member_of(organizer),
        application=application,
        player=PlayerFactory.create(),
    )
    make_state(scene.player)
    scene.link(scene.player, "made-up-platform-3")

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-3"],
        organizer=organizer.public_code.lower(),
    ).json()

    assert body["results"] == [
        _found_item(scene.player, platform_player_id="made-up-platform-3")
    ]


@pytest.mark.parametrize("make", UNAVAILABLE)
def test_an_unavailable_linked_player_is_not_found(scene: Scene, make: Any) -> None:
    hidden = make()
    if hidden.account.is_active:
        scene.link(hidden, "made-up-platform-4")
    else:
        # A link to an inactive Account cannot be made: link first.
        hidden.account.is_active = True
        hidden.account.save(update_fields=["is_active"])
        scene.link(hidden, "made-up-platform-4")
        hidden.account.is_active = False
        hidden.account.save(update_fields=["is_active"])
    make_state(hidden)

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-4"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [_not_found_item(platform_player_id="made-up-platform-4")]


def test_an_unconfirmed_link_is_not_found(scene: Scene) -> None:
    scene.link(scene.player, "made-up-platform-5", confirm=False)

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-5"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [_not_found_item(platform_player_id="made-up-platform-5")]


def test_another_organizers_link_is_not_found(scene: Scene) -> None:
    second = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=second, application=scene.application
    )
    scene.link(
        scene.player,
        "made-up-platform-6",
        organizer=second,
        member=_member_of(second),
    )

    body = _get(
        BATCH,
        scene.token(),
        platform_player_id=["made-up-platform-6"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [_not_found_item(platform_player_id="made-up-platform-6")]


def test_another_applications_link_is_not_found(scene: Scene) -> None:
    scene.link(scene.player, "made-up-platform-7")
    other = approved_application(ScopeSet.READ_ONLY)
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )

    body = _get(
        BATCH,
        _token(other),
        platform_player_id=["made-up-platform-7"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [_not_found_item(platform_player_id="made-up-platform-7")]


# Request shape


def _values(count: int) -> list[str]:
    return [generate(CodeType.PLAYER) for _ in range(count)]


def test_100_values_answer_200(scene: Scene) -> None:
    response = _get(BATCH, scene.token(), player=_values(100))

    assert response.status_code == 200
    assert len(response.json()["results"]) == 100


def _assert_count_refused(response: "Response", code: str) -> None:
    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"] == "query"
    assert item["code"] == code


def test_101_values_are_a_422_with_fixed_text(scene: Scene) -> None:
    response = _get(BATCH, scene.token(), player=_values(101))

    _assert_count_refused(response, "too_long")
    assert response.json()["errors"][0]["message"] == (
        "Enter at most 100 players and platform player IDs in total."
    )


def test_the_limit_counts_both_kinds_and_duplicates(scene: Scene) -> None:
    response = _get(
        BATCH,
        scene.token(),
        player=[scene.player.public_code] * 60,
        platform_player_id=["made-up-platform-8"] * 41,
        organizer=scene.organizer.public_code,
    )

    _assert_count_refused(response, "too_long")


def test_no_value_is_a_422_with_fixed_text(scene: Scene) -> None:
    response = _get(BATCH, scene.token())

    _assert_count_refused(response, "too_short")
    assert response.json()["errors"][0]["message"] == (
        "Enter at least one player or platform player ID."
    )


def test_a_101_value_refusal_never_depends_on_the_players(scene: Scene) -> None:
    shown = [PlayerFactory.create().public_code for _ in range(101)]
    hidden = [_hidden().public_code for _ in range(101)]

    first = _get(BATCH, scene.token(), player=shown)
    second = _get(BATCH, scene.token(), player=hidden)
    unknown = _get(BATCH, scene.token(), player=_values(101))

    assert first.status_code == second.status_code == unknown.status_code == 422
    assert first.json() == second.json() == unknown.json()


def test_a_platform_id_without_an_organizer_is_a_422(scene: Scene) -> None:
    response = _get(BATCH, scene.token(), platform_player_id=["made-up-platform-9"])

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"] == "query.organizer"
    assert item["message"] == "Name the organizer whose platform player IDs these are."
    assert "made-up-platform-9" not in response.content.decode()


def _foreign_organizer() -> str:
    return verified_organizer().public_code


def _unknown_organizer() -> str:
    return generate(CodeType.ORGANIZER)


def _malformed_organizer() -> str:
    return "not-an-organizer"


def _unverified_unrelated_organizer() -> str:
    return OrganizerFactory.create().public_code


@pytest.mark.parametrize(
    "organizer",
    [
        _foreign_organizer,
        _unknown_organizer,
        _malformed_organizer,
        _unverified_unrelated_organizer,
    ],
)
def test_an_organizer_that_does_not_act_for_the_application_is_one_422(
    scene: Scene, organizer: Any
) -> None:
    scene.link(scene.player, "made-up-platform-10")
    value = organizer()

    with CaptureQueriesContext(connection) as queries:
        response = _get(
            BATCH,
            scene.token(),
            platform_player_id=["made-up-platform-10"],
            organizer=value,
        )

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": response.json()["message"],
        "errors": [
            {
                "field": "query.organizer",
                "code": "invalid",
                "message": ORGANIZER_MESSAGE,
            }
        ],
    }
    assert value not in response.content.decode()
    sql = " ".join(query["sql"] for query in queries.captured_queries)
    assert "platform_links_platformplayerlink" not in sql
    assert "players_player" not in sql


def test_every_organizer_refusal_has_the_same_body(scene: Scene) -> None:
    bodies = [
        _get(
            BATCH,
            scene.token(),
            platform_player_id=["made-up-platform-11"],
            organizer=make(),
        ).json()
        for make in (_foreign_organizer, _unknown_organizer, _malformed_organizer)
    ]

    assert bodies[0] == bodies[1] == bodies[2]


@pytest.mark.parametrize(
    "organizer", [_foreign_organizer, _unknown_organizer, _malformed_organizer]
)
def test_an_organizer_is_checked_in_a_codes_only_request(
    scene: Scene, organizer: Any
) -> None:
    raw = scene.token()
    value = organizer()

    codes_only = _get(BATCH, raw, player=[scene.player.public_code], organizer=value)
    with_ids = _get(
        BATCH, raw, platform_player_id=["made-up-platform-12"], organizer=value
    )

    assert codes_only.status_code == 422
    assert codes_only.json() == with_ids.json()
    (item,) = codes_only.json()["errors"]
    assert item["field"] == "query.organizer"
    assert item["message"] == ORGANIZER_MESSAGE


@pytest.mark.parametrize("value", ["", " padded ", "x" * 129, "bad\x00id"])
def test_a_malformed_platform_id_is_a_422_that_never_repeats_it(
    scene: Scene, value: str
) -> None:
    response = _get(
        BATCH,
        scene.token(),
        platform_player_id=[value],
        organizer=scene.organizer.public_code,
    )

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"].startswith("query.platform_player_id")
    if value.strip():
        assert value.strip() not in response.content.decode()


# A fixed number of queries


def _query_count(path: str, raw: str, **params: Any) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = _get(path, raw, **params)
    assert response.status_code == 200
    return len(queries.captured_queries)


def test_the_batch_by_code_runs_a_fixed_number_of_queries(scene: Scene) -> None:
    raw = scene.token()
    many = [PlayerFactory.create() for _ in range(99)]
    for player in many:
        make_state(player)
    hidden = [_hidden() for _ in range(100)]

    one = _query_count(BATCH, raw, player=[scene.player.public_code])
    hundred = _query_count(
        BATCH, raw, player=[scene.player.public_code, *(p.public_code for p in many)]
    )
    none_shown = _query_count(BATCH, raw, player=[p.public_code for p in hidden])
    unknown = _query_count(BATCH, raw, player=_values(100))

    assert one == hundred == none_shown == unknown


def test_the_batch_by_platform_id_runs_a_fixed_number_of_queries(
    scene: Scene,
) -> None:
    raw = scene.token()
    ids = [f"made-up-platform-q{index}" for index in range(100)]
    for value in ids[:5]:
        player = PlayerFactory.create()
        make_state(player)
        scene.link(player, value)
    hidden = _hidden()
    make_state(hidden)
    scene.link(hidden, "made-up-platform-hidden")
    organizer = scene.organizer.public_code

    one = _query_count(BATCH, raw, platform_player_id=ids[:1], organizer=organizer)
    hundred = _query_count(BATCH, raw, platform_player_id=ids, organizer=organizer)
    unknown = _query_count(
        BATCH, raw, platform_player_id=ids[50:51], organizer=organizer
    )
    unavailable = _query_count(
        BATCH, raw, platform_player_id=["made-up-platform-hidden"], organizer=organizer
    )

    assert one == hundred == unknown == unavailable


# The answer's fields: no personal data and nothing about payment


def test_the_batch_answer_fields_are_pinned() -> None:
    assert set(PartnerRatingsOut.model_fields) == {"demonstration", "results"}
    assert set(PartnerRatingResultOut.model_fields) == {
        "player",
        "platform_player_id",
        "found",
        "code",
        "profile_url",
        "ratings",
    }


def test_the_batch_answer_names_no_player(scene: Scene) -> None:
    text = _get(BATCH, scene.token(), player=[scene.player.public_code]).content
    assert scene.player.display_name.encode() not in text


# GET /api/v1/partner/players/{code}/ratings


def test_one_players_ratings(scene: Scene) -> None:
    response = _get(_ratings_path(scene.player.public_code), scene.token())

    assert response.status_code == 200
    assert response.json() == {
        "code": scene.player.public_code,
        "profile_url": f"{settings.OPEN_PUBLIC_PROFILE_URL}{scene.player.public_code}",
        "demonstration": True,
        "ratings": _expected_ratings(scene.player),
    }


@pytest.mark.parametrize("make", UNAVAILABLE)
def test_one_unavailable_players_ratings_are_the_unknown_404(
    scene: Scene, make: Any
) -> None:
    hidden = make()
    make_state(hidden)
    raw = scene.token()

    responses = [
        _get(_ratings_path(code), raw)
        for code in (hidden.public_code, generate(CodeType.PLAYER), "not-a-code")
    ]

    for response in responses:
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


# GET /api/v1/partner/players/{code}/rating-history


def _history_item(row: RatingHistory) -> dict[str, Any]:
    row.refresh_from_db()
    return {
        "rating_format": row.rating_format,
        "kind": row.kind,
        "rating": row.rating,
        "reliability": row.reliability,
        "reliability_level": reliability_level(
            row.reliability, established=row.established
        ),
        "imported_reliability": row.imported_reliability,
        "provisional": row.provisional,
        "established": row.established,
        "spec_version": row.spec_version,
        "demonstration": True,
        "official": True,
        "recorded_at": _encoded(row.created_at),
        "delta": row.delta,
    }


def test_one_players_history_never_names_a_match(scene: Scene) -> None:
    older = make_history(
        scene.player,
        created_at=timezone.now() - timedelta(days=1),
    )
    live = make_history(
        scene.player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=MatchFactory.create(),
        delta=-0.0123456789,
    )

    response = _get(_history_path(scene.player.public_code), scene.token())

    assert response.status_code == 200
    assert response.json() == {
        "items": [_history_item(live), _history_item(older)],
        "count": 2,
    }


def test_each_history_item_carries_its_own_reliability_level(scene: Scene) -> None:
    make_history(
        scene.player,
        reliability=60.0,
        established=True,
        created_at=timezone.now() - timedelta(days=1),
    )
    make_history(scene.player, reliability=29.999, established=False)

    items = _get(_history_path(scene.player.public_code), scene.token()).json()["items"]

    assert [item["reliability_level"] for item in items] == ["new", "reliable"]


def test_one_players_history_pages(scene: Scene) -> None:
    for _ in range(3):
        make_history(scene.player)

    body = _get(
        _history_path(scene.player.public_code), scene.token(), limit=2, offset=0
    ).json()

    assert body["count"] == 3
    assert len(body["items"]) == 2


@pytest.mark.parametrize("make", UNAVAILABLE)
def test_a_hidden_history_is_the_unknown_404(scene: Scene, make: Any) -> None:
    hidden = make()
    make_history(hidden)
    raw = scene.token()

    for code in (hidden.public_code, generate(CodeType.PLAYER), "not-a-code"):
        response = _get(_history_path(code), raw)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


# Players aged 13 to 17 and stored private columns: shown like an adult


@pytest.mark.parametrize("make", SHOWN_LIKE_AN_ADULT)
def test_the_batch_shows_them_like_an_adult(scene: Scene, make: Any) -> None:
    shown = make()
    make_state(shown)
    scene.link(shown, "made-up-platform-a1")

    body = _get(
        BATCH,
        scene.token(),
        player=[shown.public_code],
        platform_player_id=["made-up-platform-a1"],
        organizer=scene.organizer.public_code,
    ).json()

    assert body["results"] == [
        _found_item(shown, sent=shown.public_code),
        _found_item(shown, platform_player_id="made-up-platform-a1"),
    ]


@pytest.mark.parametrize("make", SHOWN_LIKE_AN_ADULT)
def test_one_players_ratings_and_history_are_shown_like_an_adult(
    scene: Scene, make: Any
) -> None:
    shown = make()
    make_state(shown)
    row = make_history(shown)
    raw = scene.token()

    ratings = _get(_ratings_path(shown.public_code), raw)
    history = _get(_history_path(shown.public_code), raw)

    assert ratings.status_code == 200
    assert ratings.json() == {
        "code": shown.public_code,
        "profile_url": f"{settings.OPEN_PUBLIC_PROFILE_URL}{shown.public_code}",
        "demonstration": True,
        "ratings": _expected_ratings(shown),
    }
    assert history.status_code == 200
    assert history.json() == {"items": [_history_item(row)], "count": 1}


def test_a_minors_answer_holds_no_personal_data(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    make_state(minor)
    make_history(minor)
    raw = scene.token()

    for path in (
        _ratings_path(minor.public_code),
        _history_path(minor.public_code),
    ):
        response = _get(path, raw)
        assert response.status_code == 200
        text = response.content.decode()
        for value in (minor.first_name, minor.last_name, minor.display_name):
            assert value not in text
        for key in ("birth", "city", "region", "gender", "picture", "name"):
            assert f'"{key}' not in text
            assert f"_{key}" not in text


def test_the_batch_answer_for_a_minor_holds_no_personal_data(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    make_state(minor)
    scene.link(minor, "made-up-platform-pd")

    response = _get(
        BATCH,
        scene.token(),
        player=[minor.public_code],
        platform_player_id=["made-up-platform-pd"],
        organizer=scene.organizer.public_code,
    )

    assert response.status_code == 200
    assert [item["found"] for item in response.json()["results"]] == [True, True]
    text = response.content.decode()
    for value in (minor.first_name, minor.last_name, minor.display_name):
        assert value not in text
    for key in ("birth", "city", "region", "gender", "picture", "name"):
        assert f'"{key}' not in text
        assert f"_{key}" not in text


# Auth and scope on every operation


def _paths(scene: Scene) -> list[tuple[str, dict[str, Any]]]:
    code = scene.player.public_code
    return [
        (BATCH, {"player": [code]}),
        (_ratings_path(code), {}),
        (_history_path(code), {}),
    ]


def test_a_token_without_ratings_read_gets_403(scene: Scene) -> None:
    raw = scene.token(Scope.WEBHOOKS_MANAGE)

    for path, params in _paths(scene):
        response = _get(path, raw, **params)
        assert response.status_code == 403, path
        assert response.json()["code"] == "insufficient_scope", path


def _no_token(scene: Scene) -> str | None:
    return None


def _unapproved(scene: Scene) -> str | None:
    return _token(PartnerApplicationFactory.create())


def _suspended(scene: Scene) -> str | None:
    raw = scene.token()
    scene.application.suspended_at = timezone.now()
    scene.application.save(update_fields=["suspended_at"])
    return raw


def _revoked(scene: Scene) -> str | None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    raw = _token(application)
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])
    return raw


@pytest.mark.parametrize("token", [_no_token, _unapproved, _suspended, _revoked])
def test_a_missing_or_unusable_token_gets_401(scene: Scene, token: Any) -> None:
    raw = token(scene)

    for path, params in _paths(scene):
        response = _get(path, raw, **params)
        assert response.status_code == 401, path
        assert response.json()["code"] == "unauthorized", path
        assert "WWW-Authenticate" in response.headers, path


def test_a_signed_in_account_cannot_use_the_partner_reads(scene: Scene) -> None:
    client = Client()
    client.force_login(UserFactory.create())

    for path, params in _paths(scene):
        assert client.get(path, params).status_code == 401, path
