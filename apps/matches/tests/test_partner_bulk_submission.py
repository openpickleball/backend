"""The partner bulk match endpoint, POST /api/v1/partner/matches/bulk (#72).

Each item is a match in the open submission format (#80), checked and
recorded on its own, in its own transaction, in the single endpoint's
order (ADR 0085), with one Submission Batch for the request. Requests go
through Django's test client and the full middleware, with made-up access
tokens. Made-up data only.
"""

import json
from collections.abc import Iterator
from itertools import combinations
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import api as matches_api
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.services import BATCH_REFUSED, record_match
from apps.matches.submission_format import (
    BRACKET_LABEL_MAX,
    EVENT_LABEL_MAX,
    EXTERNAL_ID_MAX,
    LOCATION_MAX,
    PLATFORM_PLAYER_ID_MAX,
    MatchSubmissionIn,
    record_submission,
    resolve_submission,
)
from apps.matches.tests.test_partner_api import (
    MATCHES,
    PLAYED_ON,
    Scene,
    _external_id,
    _headers,
    _scene,
    _token,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config.throttling import partner_throttle

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BULK = f"{MATCHES}/bulk"
COUNT_MESSAGE = "Enter from 1 to 100 matches."


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _post_bulk(items: list[Any], raw: str | None, *, body: Any = None) -> "Response":
    return Client().post(
        BULK,
        {"matches": items} if body is None else body,
        content_type="application/json",
        headers=_headers(raw),
    )


def _bulk(scene: Scene, items: list[Any], raw: str | None = None) -> "Response":
    return _post_bulk(items, raw if raw is not None else scene.token())


def _pairs(players: list[Player], count: int) -> list[tuple[Player, Player]]:
    """``count`` singles lineups, each pair of players once, so no two
    matches are duplicates of each other."""
    pairs = list(combinations(players, 2))
    assert len(pairs) >= count
    return pairs[:count]


def _valid_items(scene: Scene, count: int) -> list[dict[str, Any]]:
    players = [PlayerFactory.create() for _ in range(15)]
    return [
        scene.payload(
            team_a=[{"code": a.public_code}],
            team_b=[{"code": b.public_code}],
        )
        for a, b in _pairs(players, count)
    ]


def _located(body: dict[str, Any], index: int) -> dict[str, Any]:
    """The single endpoint's error body with its body field paths moved to
    the bulk item at ``index``. A duplicate's item names ``match`` or
    ``external_id``, not a body path, and keeps it."""
    errors = []
    for item in body["errors"]:
        field = item["field"]
        if field == "body" or field.startswith("body."):
            field = f"body.matches.{index}" + field[len("body") :]
        errors.append({**item, "field": field})
    return {"code": body["code"], "message": body["message"], "errors": errors}


# The whole request


def test_100_valid_matches_are_recorded_in_one_request(scene: Scene) -> None:
    items = _valid_items(scene, 100)

    response = _bulk(scene, items)

    assert response.status_code == 200, response.content
    data = response.json()
    assert data["failed"] == []
    succeeded = data["succeeded"]
    assert [item["external_id"] for item in succeeded] == [
        item["external_id"] for item in items
    ]
    assert set(succeeded[0]) == {"external_id", "code"}
    matches = Match.objects.filter(public_code__in=[s["code"] for s in succeeded])
    assert matches.count() == 100
    batch = SubmissionBatch.objects.get()
    assert batch.submitted_by_application_id == scene.application.pk
    assert batch.submitted_by_user_id is None
    assert batch.event_id is None
    assert batch.club_id is None
    assert batch.expected_size == 100
    assert set(matches.values_list("submission_batch_id", flat=True)) == {batch.pk}
    assert set(matches.values_list("status", flat=True)) == {MatchStatus.CONFIRMED}
    for result in succeeded:
        match = Match.objects.get(public_code=result["code"])
        assert match.external_id == result["external_id"]


@pytest.mark.parametrize("count", [0, 101])
def test_a_count_outside_1_to_100_is_refused_as_a_whole(
    scene: Scene, count: int
) -> None:
    items = [scene.payload() for _ in range(count)]
    raw = scene.token()

    with CaptureQueriesContext(connection) as queries:
        response = _bulk(scene, items, raw)

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {"field": "body.matches", "code": "match_count", "message": COUNT_MESSAGE}
        ],
    }
    assert not Match.objects.exists()
    assert not SubmissionBatch.objects.exists()
    read = " ".join(query["sql"] for query in queries.captured_queries)
    for table in ("events_event", "players_player", "matches_"):
        assert table not in read


def test_a_body_without_a_list_is_a_422(scene: Scene) -> None:
    response = _post_bulk([], scene.token(), body={"matches": "not-a-list"})

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"] == "body.matches"
    assert not SubmissionBatch.objects.exists()


def test_one_invalid_match_does_not_block_valid_ones(scene: Scene) -> None:
    other_event = EventFactory.create(organizer=verified_organizer())
    valid = scene.payload()
    forbidden = scene.payload(event=other_event.public_code)
    bad_score = scene.payload(
        team_a=[{"code": scene.players[2].public_code}],
        games=[{"team_a": 11, "team_b": 10}],
    )
    later_valid = scene.payload(
        team_a=[{"code": scene.players[2].public_code}],
        team_b=[{"code": scene.players[3].public_code}],
    )

    response = _bulk(scene, [valid, forbidden, bad_score, later_valid])

    assert response.status_code == 200
    data = response.json()
    assert [item["external_id"] for item in data["succeeded"]] == [
        valid["external_id"],
        later_valid["external_id"],
    ]
    failed = data["failed"]
    assert [item["external_id"] for item in failed] == [
        forbidden["external_id"],
        bad_score["external_id"],
    ]
    assert failed[0]["code"] == "forbidden"
    assert failed[0]["errors"] == []
    assert failed[1]["code"] == "validation_error"
    assert failed[1]["errors"]
    assert all(e["field"].startswith("body.matches.2.") for e in failed[1]["errors"])
    assert Match.objects.count() == 2


def test_an_item_that_does_not_parse_fails_only_itself(scene: Scene) -> None:
    no_id = scene.payload()
    del no_id["external_id"]
    bad_id = scene.payload(external_id=" made-up-padded ")
    bad_format = scene.payload(format="triples")
    valid = scene.payload(
        team_a=[{"code": scene.players[2].public_code}],
        team_b=[{"code": scene.players[3].public_code}],
    )

    response = _bulk(scene, ["not-a-match", no_id, bad_id, bad_format, valid])

    assert response.status_code == 200
    data = response.json()
    assert [item["external_id"] for item in data["succeeded"]] == [valid["external_id"]]
    failed = data["failed"]
    assert [item["external_id"] for item in failed] == [
        None,
        None,
        None,
        bad_format["external_id"],
    ]
    assert {item["code"] for item in failed} == {"validation_error"}
    assert all(e["field"].startswith("body.matches.0") for e in failed[0]["errors"])
    assert failed[1]["errors"][0]["field"] == "body.matches.1.external_id"
    assert failed[2]["errors"][0]["field"] == "body.matches.2.external_id"
    assert failed[3]["errors"][0]["field"] == "body.matches.3.format"
    assert "made-up-padded" not in response.content.decode()


# Each failure carries the single endpoint's error body


def _unknown_event(scene: Scene) -> dict[str, Any]:
    return scene.payload(event="E-0000-0000", team_a=[{"code": "P-0000-0000"}])


def _forbidden_event(scene: Scene) -> dict[str, Any]:
    event = EventFactory.create(organizer=verified_organizer())
    return scene.payload(event=event.public_code)


def _club_not_granted(scene: Scene) -> dict[str, Any]:
    return scene.payload(club=ClubFactory.create().public_code)


def _bad_scores(scene: Scene) -> dict[str, Any]:
    return scene.payload(
        games=[{"team_a": 11, "team_b": 10}, {"team_a": 15, "team_b": 2}]
    )


def _unknown_player(scene: Scene) -> dict[str, Any]:
    return scene.payload(team_b=[{"code": "P-0000-0000"}])


def _unmapped_player(scene: Scene) -> dict[str, Any]:
    return scene.payload(team_b=[{"platform_player_id": "made-up-platform-9"}])


def _parse_error(scene: Scene) -> dict[str, Any]:
    return scene.payload(format="triples", games=[])


def _repeated_external_id(scene: Scene) -> dict[str, Any]:
    first = scene.post(scene.payload(external_id="made-up-repeat"))
    assert first.status_code == 201
    return scene.payload(
        external_id="made-up-repeat", games=[{"team_a": 11, "team_b": 3}]
    )


def _own_exact_duplicate(scene: Scene) -> dict[str, Any]:
    first = scene.post(scene.payload())
    assert first.status_code == 201
    return scene.payload()


def _other_submitters_duplicate(scene: Scene) -> dict[str, Any]:
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )
    submission = MatchSubmissionIn.model_validate(scene.payload())
    record_submission(
        submission, resolve_submission(submission), submitted_by_application=other
    )
    return scene.payload()


@pytest.mark.parametrize(
    "failing",
    [
        _unknown_event,
        _forbidden_event,
        _club_not_granted,
        _bad_scores,
        _unknown_player,
        _unmapped_player,
        _parse_error,
        _repeated_external_id,
        _own_exact_duplicate,
        _other_submitters_duplicate,
    ],
)
def test_a_failure_has_the_single_endpoints_error_body(
    scene: Scene, failing: Any
) -> None:
    item = failing(scene)
    single = scene.post(item)
    assert single.status_code in (403, 409, 422)
    valid = scene.payload(
        team_a=[{"code": scene.players[2].public_code}],
        team_b=[{"code": scene.players[3].public_code}],
    )

    response = _bulk(scene, [valid, item])

    assert response.status_code == 200
    (failure,) = response.json()["failed"]
    assert failure == {"external_id": item["external_id"], **_located(single.json(), 1)}


def test_a_repeated_external_id_always_names_the_earlier_match(scene: Scene) -> None:
    first = scene.payload(external_id="made-up-twice")
    second = scene.payload(
        external_id="made-up-twice", games=[{"team_a": 11, "team_b": 2}]
    )

    response = _bulk(scene, [first, second])

    data = response.json()
    (recorded,) = data["succeeded"]
    (failure,) = data["failed"]
    assert failure["external_id"] == "made-up-twice"
    assert failure["code"] == "duplicate_match"
    assert failure["errors"] == [
        {
            "field": "external_id",
            "code": "duplicate_external_id",
            "message": failure["message"],
            "existing_code": recorded["code"],
        }
    ]
    assert Match.objects.count() == 1


def test_resubmitting_a_batch_creates_nothing_and_lists_every_match(
    scene: Scene,
) -> None:
    items = _valid_items(scene, 5)
    first = _bulk(scene, items).json()
    codes = {item["external_id"]: item["code"] for item in first["succeeded"]}
    counts = (Match.objects.count(), SubmissionBatch.objects.count())

    response = _bulk(scene, items)

    assert response.status_code == 200
    data = response.json()
    assert data["succeeded"] == []
    assert [item["external_id"] for item in data["failed"]] == [
        item["external_id"] for item in items
    ]
    for failure in data["failed"]:
        assert failure["code"] == "duplicate_match"
        (error,) = failure["errors"]
        assert error["code"] == "duplicate_external_id"
        assert error["existing_code"] == codes[failure["external_id"]]
    assert (Match.objects.count(), SubmissionBatch.objects.count()) == counts


def test_a_batch_never_confirms_a_pending_self_report(scene: Scene) -> None:
    players = scene.players
    pending = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match

    response = _bulk(scene, [scene.payload()])

    (failure,) = response.json()["failed"]
    assert failure["code"] == "duplicate_match"
    (error,) = failure["errors"]
    assert error["code"] == "duplicate_match"
    assert "existing_code" not in error
    assert pending.public_code not in response.content.decode()
    pending.refresh_from_db()
    assert pending.status == MatchStatus.PENDING
    assert not SubmissionBatch.objects.filter(matches__isnull=False).exists()


# Authority before resolution, and per-item Organizers


def test_a_forbidden_item_resolves_no_player_or_link(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def resolver_for(application: PartnerApplication) -> Any:
        def resolve(organizer_id: int, platform_player_id: str) -> Player | None:
            calls.append(platform_player_id)
            return None

        return resolve

    monkeypatch.setattr(matches_api, "platform_player_resolver", resolver_for)
    event = EventFactory.create(organizer=verified_organizer())
    item = scene.payload(
        event=event.public_code,
        club="C-0000-0000",
        team_a=[{"code": scene.players[0].public_code}],
        team_b=[{"platform_player_id": "made-up-unknown"}],
    )
    raw = scene.token()

    with CaptureQueriesContext(connection) as queries:
        response = _bulk(scene, [item, item | {"external_id": _external_id()}], raw)

    data = response.json()
    assert [failure["code"] for failure in data["failed"]] == ["forbidden"] * 2
    assert calls == []
    read = " ".join(query["sql"] for query in queries.captured_queries)
    assert "players_player" not in read
    assert "clubs_club" not in read
    assert "platform_links" not in read
    assert not SubmissionBatch.objects.exists()


def test_platform_ids_resolve_through_each_items_own_organizer(
    scene: Scene,
) -> None:
    second = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=second, application=scene.application
    )
    second_event = EventFactory.create(organizer=second)
    scene.link(scene.players[1], "made-up-platform-1")
    linked = scene.payload(team_b=[{"platform_player_id": "made-up-platform-1"}])
    elsewhere = scene.payload(
        event=second_event.public_code,
        team_b=[{"platform_player_id": "made-up-platform-1"}],
    )

    response = _bulk(scene, [linked, elsewhere])

    data = response.json()
    assert [item["external_id"] for item in data["succeeded"]] == [
        linked["external_id"]
    ]
    (failure,) = data["failed"]
    assert failure["errors"] == [
        {
            "field": "body.matches.1.team_b.0",
            "code": "unmapped_player",
            "message": (
                "No confirmed mapping links this platform player ID to an OPEN player."
            ),
        }
    ]


def test_a_batch_refusal_is_reported_as_forbidden(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.matches import partner_submissions

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(BATCH_REFUSED)

    monkeypatch.setattr(partner_submissions, "record_submission", refuse)

    response = _bulk(scene, [scene.payload()])

    assert response.status_code == 200
    (failure,) = response.json()["failed"]
    assert failure["code"] == "forbidden"
    assert failure["errors"] == []
    assert BATCH_REFUSED not in response.content.decode()


# Batch, notices, and rating work


def test_no_batch_is_created_when_nothing_is_recorded(scene: Scene) -> None:
    response = _bulk(scene, [_bad_scores(scene), _unknown_event(scene), "not-a-match"])

    assert response.status_code == 200
    assert response.json()["succeeded"] == []
    assert not SubmissionBatch.objects.exists()


@pytest.fixture
def batch_notices() -> Iterator[mock.MagicMock]:
    from apps.matches.tasks import send_batch_notices

    with mock.patch.object(send_batch_notices, "delay") as patched:
        yield patched


@pytest.fixture
def ratings_queue() -> Iterator[mock.MagicMock]:
    from apps.ratings.tasks import update_ratings_for_match

    with mock.patch.object(update_ratings_for_match, "delay") as patched:
        yield patched


def test_batch_notices_are_scheduled_once_for_the_request(
    scene: Scene,
    batch_notices: mock.MagicMock,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    items = [*_valid_items(scene, 3), _bad_scores(scene)]

    with django_capture_on_commit_callbacks(execute=True):
        response = _bulk(scene, items)

    assert len(response.json()["succeeded"]) == 3
    batch = SubmissionBatch.objects.get()
    batch_notices.assert_called_once_with(batch.pk)


def test_no_notices_when_nothing_is_recorded(
    scene: Scene,
    batch_notices: mock.MagicMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _bulk(scene, [_bad_scores(scene)])

    batch_notices.assert_not_called()


def test_rating_work_is_only_queued_never_run_in_the_request(
    scene: Scene,
    batch_notices: mock.MagicMock,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    items = _valid_items(scene, 3)

    with (
        mock.patch(
            "apps.ratings.services.update_ratings_for_match",
            side_effect=AssertionError("rating work ran in the request"),
        ) as live_update,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _bulk(scene, items)

    codes = [item["code"] for item in response.json()["succeeded"]]
    ids = list(Match.objects.filter(public_code__in=codes).values_list("pk", flat=True))
    assert sorted(call.args[0] for call in ratings_queue.call_args_list) == sorted(ids)
    live_update.assert_not_called()


def test_an_organizer_in_its_trial_records_pending_trial_matches(
    batch_notices: mock.MagicMock,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    trial = _scene(trial=True)
    items = _valid_items(trial, 3)

    with django_capture_on_commit_callbacks(execute=True):
        response = _bulk(trial, items)

    assert response.status_code == 200, response.content
    codes = [item["code"] for item in response.json()["succeeded"]]
    matches = list(Match.objects.filter(public_code__in=codes))
    assert len(matches) == 3
    batch = SubmissionBatch.objects.get()
    for match in matches:
        assert match.status == MatchStatus.PENDING
        assert match.organizer_trial
        assert match.submission_batch_id == batch.pk
    ids = [str(match.pk) for match in matches]
    assert not AuditEvent.objects.filter(
        action=AuditAction.MATCH_CONFIRM,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id__in=ids,
    ).exists()
    assert (
        AuditEvent.objects.filter(
            action=AuditAction.MATCH_TRIAL_RECORD,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id__in=ids,
        ).count()
        == 3
    )
    ratings_queue.assert_not_called()
    batch_notices.assert_called_once_with(batch.pk)


def test_the_same_lineup_twice_in_one_request_is_a_duplicate(scene: Scene) -> None:
    first = scene.payload(external_id="made-up-lineup-1")
    second = scene.payload(external_id="made-up-lineup-2")

    response = _bulk(scene, [first, second])

    data = response.json()
    (recorded,) = data["succeeded"]
    assert recorded["external_id"] == "made-up-lineup-1"
    (failure,) = data["failed"]
    assert failure["external_id"] == "made-up-lineup-2"
    assert failure["code"] == "duplicate_match"
    (error,) = failure["errors"]
    assert error["code"] == "duplicate_match"
    assert error["existing_code"] == recorded["code"]
    assert Match.objects.count() == 1


def test_a_first_item_that_fails_in_record_match_leaves_no_batch_behind(
    scene: Scene,
) -> None:
    duplicate = _other_submitters_duplicate(scene)
    existing = Match.objects.get()
    (valid,) = _valid_items(scene, 1)

    response = _bulk(scene, [duplicate, valid])

    data = response.json()
    (failure,) = data["failed"]
    assert failure["external_id"] == duplicate["external_id"]
    assert failure["code"] == "duplicate_match"
    (recorded,) = data["succeeded"]
    batch = SubmissionBatch.objects.get()
    assert batch.expected_size == 2
    assert batch.submitted_by_application_id == scene.application.pk
    assert list(Match.objects.filter(submission_batch=batch)) == [
        Match.objects.get(public_code=recorded["code"])
    ]
    assert Match.objects.count() == 2
    existing.refresh_from_db()
    assert existing.submission_batch_id is None


# Partner rules


@pytest.mark.parametrize("minor", [True, False])
def test_a_result_names_no_player(scene: Scene, minor: bool) -> None:
    # A player aged 13 to 17 is shared like an adult (ADR 0123), but a
    # bulk result names no player at all, shared or not.
    player = PlayerFactory.create(minor=minor)
    scene.link(player, "made-up-platform-3")
    item = scene.payload(team_b=[{"platform_player_id": "made-up-platform-3"}])

    response = _bulk(scene, [item])

    (result,) = response.json()["succeeded"]
    assert set(result) == {"external_id", "code"}
    content = response.content.decode()
    assert player.public_code not in content
    assert "made-up-platform-3" not in content


def _no_token(scene: Scene) -> str | None:
    return None


def _unapproved(scene: Scene) -> str | None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    return _token(application, "matches:read matches:write")


def _suspended(scene: Scene) -> str | None:
    from django.utils import timezone

    raw = scene.token()
    scene.application.suspended_at = timezone.now()
    scene.application.save(update_fields=["suspended_at"])
    return raw


@pytest.mark.parametrize("token", [_no_token, _unapproved, _suspended])
def test_a_missing_or_unusable_token_is_401(scene: Scene, token: Any) -> None:
    response = _post_bulk([scene.payload()], token(scene))

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert not Match.objects.exists()


def test_bulk_needs_matches_write(scene: Scene) -> None:
    response = _bulk(scene, [scene.payload()], scene.token(Scope.MATCHES_READ))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert not Match.objects.exists()


def test_a_bulk_request_counts_once_against_the_partner_throttle(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.clear()
    monkeypatch.setattr(partner_throttle, "timer", lambda: 1_000_000.0)
    monkeypatch.setattr(settings, "API_PARTNER_THROTTLE_PER_MINUTE", 1)
    raw = scene.token()

    first = _bulk(scene, _valid_items(scene, 3), raw)
    second = _bulk(scene, [scene.payload()], raw)

    cache.clear()
    assert first.status_code == 200
    assert second.status_code == 429


# The body limit


def _widest(limit: int) -> str:
    """``limit`` characters whose JSON encoding (``ensure_ascii``) is
    longest: an astral character, written as two escapes of 6 bytes."""
    return "\U0001f3d3" * limit


def test_the_largest_valid_batch_fits_the_body_limit(scene: Scene) -> None:
    team = [{"platform_player_id": _widest(PLATFORM_PLAYER_ID_MAX)} for _ in range(2)]
    item = scene.payload(
        external_id=_widest(EXTERNAL_ID_MAX),
        club="C-0000-0000",
        location=_widest(LOCATION_MAX),
        event_label=_widest(EVENT_LABEL_MAX),
        bracket_label=_widest(BRACKET_LABEL_MAX),
        format="doubles",
        scoring_type="side_out",
        best_of=5,
        game_target=21,
        team_a=team,
        team_b=team,
        games=[{"team_a": 21, "team_b": 19}] * 5,
    )
    body = json.dumps({"matches": [item] * 100}, ensure_ascii=True).encode()
    assert len(body) < settings.DATA_UPLOAD_MAX_MEMORY_SIZE

    response = Client().post(
        BULK, body, content_type="application/json", headers=_headers(scene.token())
    )

    assert response.status_code == 200
    assert len(response.json()["failed"]) == 100
