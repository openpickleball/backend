"""The partner bulk check, POST /api/v1/partner/matches/bulk/check (#296).

The check takes the bulk endpoint's body (#72) and answers which matches
would be recorded and which would fail, with the bulk endpoint's reasons,
writing nothing (ADR 0092). Requests go through Django's test client and
the full middleware, with made-up access tokens. Made-up data only.
"""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from celery import Celery
from celery.app.task import Task
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.dispatch import Signal
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import api as matches_api
from apps.matches import partner_submissions
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.partner_submissions import check_partner_bulk, shared_resolver
from apps.matches.services import DuplicateKind, DuplicateMatchError, record_match
from apps.matches.signals import (
    match_changed,
    match_confirmed,
    match_corrected,
    match_voided,
)
from apps.matches.submission_format import (
    MatchSubmissionIn,
    check_submission,
    record_submission,
    resolve_submission,
)
from apps.matches.tests.factories import void_for_test
from apps.matches.tests.test_partner_api import (
    MATCHES,
    PLAYED_ON,
    Scene,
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
from apps.platform_links.services import platform_player_resolver
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.models import IssuedCode
from config.throttling import partner_throttle

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BULK = f"{MATCHES}/bulk"
CHECK = f"{BULK}/check"
COUNT_MESSAGE = "Enter from 1 to 100 matches."


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _post(path: str, items: list[Any], raw: str | None) -> "Response":
    return Client().post(
        path,
        {"matches": items},
        content_type="application/json",
        headers=_headers(raw),
    )


def _check(scene: Scene, items: list[Any], raw: str | None = None) -> "Response":
    return _post(CHECK, items, raw if raw is not None else scene.token())


def _bulk(scene: Scene, items: list[Any], raw: str | None = None) -> "Response":
    return _post(BULK, items, raw if raw is not None else scene.token())


def _singles(
    scene: Scene, a: Player, b: Player, games: list[tuple[int, int]] | None = None
) -> dict[str, Any]:
    return scene.payload(
        team_a=[{"code": a.public_code}],
        team_b=[{"code": b.public_code}],
        games=[{"team_a": x, "team_b": y} for x, y in (games or [(11, 7)])],
    )


def _row_counts() -> dict[str, int]:
    """Rows in every table of the database."""
    counts: dict[str, int] = {}
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names():
            cursor.execute(f"SELECT count(*) FROM {connection.ops.quote_name(table)}")  # noqa: S608 - table names from the test database, quoted
            row = cursor.fetchone()
            assert row is not None
            counts[table] = row[0]
    return counts


def _no_code(kind: DuplicateKind) -> str:
    return DuplicateMatchError(kind, None).message


# The answer


def test_valid_matches_pass_in_request_order_and_nothing_is_written(
    scene: Scene,
) -> None:
    players = [PlayerFactory.create() for _ in range(6)]
    items = [
        _singles(scene, players[0], players[1]),
        _singles(scene, players[2], players[3]),
        _singles(scene, players[4], players[5]),
    ]
    raw = scene.token()
    before = _row_counts()

    response = _check(scene, items, raw)

    assert response.status_code == 200, response.content
    assert response.json() == {
        "passed": [{"external_id": item["external_id"]} for item in items],
        "failed": [],
    }
    assert _row_counts() == before


@pytest.mark.parametrize("count", [0, 101])
def test_a_count_outside_1_to_100_is_refused_as_a_whole(
    scene: Scene, count: int
) -> None:
    items = [scene.payload() for _ in range(count)]
    raw = scene.token()

    with CaptureQueriesContext(connection) as queries:
        response = _check(scene, items, raw)

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {"field": "body.matches", "code": "match_count", "message": COUNT_MESSAGE}
        ],
    }
    read = " ".join(query["sql"] for query in queries.captured_queries)
    for table in ("events_event", "players_player", "matches_"):
        assert table not in read


def test_an_item_that_does_not_parse_fails_only_itself(scene: Scene) -> None:
    bad_id = scene.payload(external_id=" made-up-padded ")
    bad_format = scene.payload(format="triples")
    valid = scene.payload()

    response = _check(scene, ["not-a-match", bad_id, bad_format, valid])

    assert response.status_code == 200
    data = response.json()
    assert data["passed"] == [{"external_id": valid["external_id"]}]
    failed = data["failed"]
    assert [item["external_id"] for item in failed] == [
        None,
        None,
        bad_format["external_id"],
    ]
    assert failed[1]["errors"][0]["field"] == "body.matches.1.external_id"
    assert failed[2]["errors"][0]["field"] == "body.matches.2.format"
    assert "made-up-padded" not in response.content.decode()


# Matches the real endpoint, item by item


@pytest.fixture
def comparison(scene: Scene) -> tuple[list[Any], dict[str, str]]:
    """A batch with every kind of result, and the external ID of each
    item that repeats an earlier item of the same request, mapped to that
    earlier item's."""
    p = [PlayerFactory.create() for _ in range(24)]
    minor = PlayerFactory.create(minor=True)
    removed = PlayerFactory.create()
    removed.birth_year = None
    removed.birth_month = None
    removed.save(update_fields=["birth_year", "birth_month"])
    scene.link(p[20], "made-up-platform-ok")

    # Already in the Ledger: the application's own match, another
    # application's, and a player's pending self-report.
    own = _singles(scene, p[0], p[1])
    assert scene.post(own).status_code == 201
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )
    others = MatchSubmissionIn.model_validate(_singles(scene, p[2], p[3]))
    record_submission(
        others, resolve_submission(others), submitted_by_application=other
    )
    record_match(
        format=MatchFormat.SINGLES,
        team_a=[p[4]],
        team_b=[p[5]],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=p[4].account,
    )

    forbidden_event = EventFactory.create(organizer=verified_organizer())
    valid_1 = _singles(scene, p[6], p[7])
    valid_2 = _singles(scene, p[8], p[9])
    forbidden = _singles(scene, p[10], p[11]) | {"event": forbidden_event.public_code}
    no_consent = _singles(scene, p[12], p[13]) | {
        "club": ClubFactory.create().public_code
    }
    lineup_again = _singles(scene, p[6], p[7])
    id_again = _singles(scene, p[14], p[15]) | {"external_id": valid_2["external_id"]}
    items: list[Any] = [
        valid_1,
        valid_2,
        _singles(scene, p[16], p[17], [(11, 10)]),
        "not-a-match",
        scene.payload(event="E-0000-0000", team_a=[{"code": "P-0000-0000"}]),
        forbidden,
        no_consent,
        scene.payload(team_b=[{"platform_player_id": "made-up-platform-9"}]),
        lineup_again,
        id_again,
        # Repeats of earlier items that failed: these pass.
        _singles(scene, p[18], p[19]) | {"external_id": forbidden["external_id"]},
        _singles(scene, p[12], p[13]),
        # Duplicates of stored matches.
        _singles(scene, p[0], p[1]),
        _singles(scene, p[21], p[22]) | {"external_id": own["external_id"]},
        _singles(scene, p[2], p[3]),
        _singles(scene, p[4], p[5]),
        # A near duplicate passes and is flagged on submission.
        _singles(scene, p[8], p[9], [(11, 9)]),
        # A player aged 13 to 17 and a player whose birth year and month
        # were removed both play.
        _singles(scene, minor, p[23]),
        _singles(scene, removed, p[20], [(11, 4)]),
        scene.payload(
            team_a=[{"code": p[23].public_code}],
            team_b=[{"platform_player_id": "made-up-platform-ok"}],
            games=[{"team_a": 11, "team_b": 2}],
        ),
    ]
    return items, {
        lineup_again["external_id"]: valid_1["external_id"],
        id_again["external_id"]: valid_2["external_id"],
    }


def _compare(
    scene: Scene, items: list[Any], repeats: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the check, then the bulk request, on ``items``, and assert they
    agree item by item. ``repeats`` maps the external ID of each item that
    repeats an earlier item of the request to that earlier item's: the
    bulk request names the earlier match's code, the check names none.
    Returns both answers."""
    raw = scene.token()
    before = _row_counts()

    checked = _check(scene, items, raw)

    assert checked.status_code == 200, checked.content
    assert _row_counts() == before
    submitted = _bulk(scene, items, raw)
    assert submitted.status_code == 200, submitted.content
    check = checked.json()
    real = submitted.json()
    assert check["passed"] == [
        {"external_id": item["external_id"]} for item in real["succeeded"]
    ]
    assert len(check["failed"]) == len(real["failed"])
    codes = {item["external_id"]: item["code"] for item in real["succeeded"]}
    seen_repeats: set[str] = set()
    for found, expected in zip(check["failed"], real["failed"], strict=True):
        if expected["external_id"] in repeats:
            seen_repeats.add(expected["external_id"])
            (real_error,) = expected["errors"]
            # The real endpoint names the match an earlier item recorded;
            # the check has none to name.
            earlier = repeats[expected["external_id"]]
            assert real_error["existing_code"] == codes[earlier]
            kind = DuplicateKind(real_error["code"])
            message = _no_code(kind)
            no_code_error = {
                key: value
                for key, value in real_error.items()
                if key != "existing_code"
            }
            expected = {
                **expected,
                "message": message,
                "errors": [{**no_code_error, "message": message}],
            }
        assert found == expected
    assert seen_repeats == set(repeats)
    return check, real


def test_the_check_answers_what_the_bulk_endpoint_then_does(
    scene: Scene, comparison: tuple[list[Any], dict[str, str]]
) -> None:
    items, repeats = comparison

    check, _real = _compare(scene, items, repeats)

    assert len(check["passed"]) == 8
    assert len(check["failed"]) == len(items) - 8


def test_the_check_agrees_while_the_organizer_is_in_its_trial() -> None:
    trial = _scene(trial=True)
    p = [PlayerFactory.create() for _ in range(4)]
    first = _singles(trial, p[0], p[1])
    again = _singles(trial, p[0], p[1])
    items = [
        first,
        _singles(trial, p[2], p[3]),
        again,
        # Fails score validation (not won by 2).
        _singles(trial, p[2], p[3], [(11, 10)]),
        # A near duplicate of the second item: it passes.
        _singles(trial, p[2], p[3], [(11, 9)]),
    ]

    check, _real = _compare(trial, items, {again["external_id"]: first["external_id"]})

    assert len(check["passed"]) == 3
    assert set(
        Match.objects.filter(submitted_by_application=trial.application).values_list(
            "status", flat=True
        )
    ) == {MatchStatus.PENDING}


def test_an_external_id_of_the_applications_voided_match_fails_with_its_code(
    scene: Scene,
) -> None:
    p = [PlayerFactory.create() for _ in range(4)]
    stored = _singles(scene, p[0], p[1])
    response = scene.post(stored)
    assert response.status_code == 201
    voided = Match.objects.get(public_code=response.json()["code"])
    void_for_test(voided)
    reused = _singles(scene, p[2], p[3]) | {"external_id": stored["external_id"]}

    check, _real = _compare(scene, [reused], {})

    (failure,) = check["failed"]
    assert failure["errors"] == [
        {
            "field": "external_id",
            "code": "duplicate_external_id",
            "message": failure["message"],
            "existing_code": voided.public_code,
        }
    ]


def test_a_doubles_repeat_with_the_teams_swapped_agrees(scene: Scene) -> None:
    p = [PlayerFactory.create() for _ in range(4)]
    codes = [{"code": player.public_code} for player in p]
    first = scene.payload(
        format="doubles",
        team_a=codes[:2],
        team_b=codes[2:],
        games=[{"team_a": 11, "team_b": 7}],
    )
    swapped = scene.payload(
        format="doubles",
        team_a=[codes[3], codes[2]],
        team_b=[codes[1], codes[0]],
        games=[{"team_a": 7, "team_b": 11}],
    )

    check, _real = _compare(
        scene, [first, swapped], {swapped["external_id"]: first["external_id"]}
    )

    assert check["passed"] == [{"external_id": first["external_id"]}]


def test_a_repeat_naming_a_player_by_platform_id_agrees(scene: Scene) -> None:
    p = [PlayerFactory.create() for _ in range(2)]
    scene.link(p[1], "made-up-platform-same")
    by_code = _singles(scene, p[0], p[1])
    by_platform_id = scene.payload(
        team_a=[{"code": p[0].public_code}],
        team_b=[{"platform_player_id": "made-up-platform-same"}],
    )

    check, _real = _compare(
        scene,
        [by_code, by_platform_id],
        {by_platform_id["external_id"]: by_code["external_id"]},
    )

    assert check["passed"] == [{"external_id": by_code["external_id"]}]


def test_duplicates_of_stored_matches_name_a_code_only_by_the_submission_rule(
    scene: Scene, comparison: tuple[list[Any], dict[str, str]]
) -> None:
    items, _repeats = comparison

    response = _check(scene, items)

    by_id = {item["external_id"]: item for item in response.json()["failed"]}
    own_lineup, own_id, others, pending = (
        by_id[items[index]["external_id"]] for index in (12, 13, 14, 15)
    )
    own_code = Match.objects.get(external_id=items[13]["external_id"]).public_code
    assert own_lineup["errors"][0]["existing_code"] == own_code
    assert own_id["errors"][0] == {
        "field": "external_id",
        "code": "duplicate_external_id",
        "message": own_id["message"],
        "existing_code": own_code,
    }
    for unnamed in (others, pending):
        (error,) = unnamed["errors"]
        assert error["code"] == "duplicate_match"
        assert "existing_code" not in error
    for match in Match.objects.exclude(external_id=items[13]["external_id"]):
        assert match.public_code not in response.content.decode()
    pending_match = Match.objects.get(submitted_by_user__isnull=False)
    assert pending_match.status == MatchStatus.PENDING


def test_a_repeat_of_an_item_that_passed_has_no_code(scene: Scene) -> None:
    first = scene.payload(external_id="made-up-twice")
    same_id = scene.payload(
        external_id="made-up-twice", games=[{"team_a": 11, "team_b": 2}]
    )
    same_lineup = scene.payload()

    response = _check(scene, [first, same_id, same_lineup])

    data = response.json()
    assert data["passed"] == [{"external_id": "made-up-twice"}]
    id_failure, lineup_failure = data["failed"]
    assert id_failure == {
        "external_id": "made-up-twice",
        "code": "duplicate_match",
        "message": _no_code(DuplicateKind.DUPLICATE_EXTERNAL_ID),
        "errors": [
            {
                "field": "external_id",
                "code": "duplicate_external_id",
                "message": _no_code(DuplicateKind.DUPLICATE_EXTERNAL_ID),
            }
        ],
    }
    assert lineup_failure == {
        "external_id": same_lineup["external_id"],
        "code": "duplicate_match",
        "message": _no_code(DuplicateKind.DUPLICATE_MATCH),
        "errors": [
            {
                "field": "match",
                "code": "duplicate_match",
                "message": _no_code(DuplicateKind.DUPLICATE_MATCH),
            }
        ],
    }


def test_a_repeat_of_an_item_that_failed_is_checked_on_its_own(scene: Scene) -> None:
    bad = scene.payload(games=[{"team_a": 11, "team_b": 10}])
    again = scene.payload(external_id=bad["external_id"])

    response = _check(scene, [bad, again])

    data = response.json()
    assert data["passed"] == [{"external_id": bad["external_id"]}]
    (failure,) = data["failed"]
    assert failure["code"] == "validation_error"


# Refusals


def test_a_refused_item_gets_only_the_fixed_reason(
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
        games=[{"team_a": 11, "team_b": 10}],
    )
    single = scene.post(item)
    assert single.status_code == 403
    raw = scene.token()

    with CaptureQueriesContext(connection) as queries:
        response = _check(scene, [item], raw)

    assert response.json() == {
        "passed": [],
        "failed": [{"external_id": item["external_id"], **single.json()}],
    }
    assert response.json()["failed"][0]["errors"] == []
    assert calls == []
    read = " ".join(query["sql"] for query in queries.captured_queries)
    assert "players_player" not in read
    assert "clubs_club" not in read
    assert "platform_links" not in read


def _no_token(scene: Scene) -> str | None:
    return None


def _unapproved(scene: Scene) -> str | None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    return _token(application, "matches:read matches:write")


@pytest.mark.parametrize("token", [_no_token, _unapproved])
def test_a_missing_or_unusable_token_is_401(scene: Scene, token: Any) -> None:
    response = _post(CHECK, [scene.payload()], token(scene))

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_the_check_needs_matches_write(scene: Scene) -> None:
    response = _check(scene, [scene.payload()], scene.token(Scope.MATCHES_READ))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_a_check_counts_once_against_the_partner_throttle(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.clear()
    monkeypatch.setattr(partner_throttle, "timer", lambda: 1_000_000.0)
    monkeypatch.setattr(settings, "API_PARTNER_THROTTLE_PER_MINUTE", 2)
    raw = scene.token()
    players = [PlayerFactory.create() for _ in range(6)]
    items = [
        _singles(scene, players[0], players[1]),
        _singles(scene, players[2], players[3]),
        _singles(scene, players[4], players[5]),
    ]

    # A check of three matches spends one of the two requests, so one
    # bulk request still fits, and the next request is refused.
    first = _check(scene, items, raw)
    second = _bulk(scene, [items[0]], raw)
    third = _check(scene, [items[1]], raw)

    cache.clear()
    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429
    assert Match.objects.filter(submitted_by_application=scene.application).count() == 1


# Writes nothing


@pytest.fixture
def signals_sent() -> Iterator[list[str]]:
    sent: list[str] = []
    watched: dict[str, Signal] = {
        "match_confirmed": match_confirmed,
        "match_changed": match_changed,
        "match_corrected": match_corrected,
        "match_voided": match_voided,
        "pre_save": pre_save,
        "post_save": post_save,
        "pre_delete": pre_delete,
        "post_delete": post_delete,
    }
    receivers: list[tuple[Signal, Callable[..., None]]] = []
    for name, signal in watched.items():

        def receiver(*args: Any, _name: str = name, **kwargs: Any) -> None:
            sent.append(_name)

        signal.connect(receiver, weak=False)
        receivers.append((signal, receiver))
    yield sent
    for signal, receiver in receivers:
        signal.disconnect(receiver)


def test_a_check_writes_nothing_and_sends_nothing(
    scene: Scene,
    comparison: tuple[list[Any], dict[str, str]],
    signals_sent: list[str],
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    items, _repeats = comparison

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the check recorded a match")

    monkeypatch.setattr(partner_submissions, "record_partner_submission", never)
    monkeypatch.setattr(partner_submissions, "record_submission", never)
    raw = scene.token()
    before = _row_counts()
    codes = IssuedCode.objects.count()
    signals_sent.clear()

    with (
        django_capture_on_commit_callbacks() as callbacks,
        CaptureQueriesContext(connection) as queries,
    ):
        response = _check(scene, items, raw)

    assert response.status_code == 200, response.content
    assert response.json()["passed"]
    assert _row_counts() == before
    assert IssuedCode.objects.count() == codes
    assert callbacks == []
    assert signals_sent == []
    sql = " ".join(query["sql"] for query in queries.captured_queries).upper()
    for forbidden in (
        "PG_ADVISORY",
        "FOR UPDATE",
        "FOR NO KEY UPDATE",
        "FOR SHARE",
        "FOR KEY SHARE",
    ):
        assert forbidden not in sql
    for write in ("INSERT INTO", "UPDATE ", "DELETE FROM"):
        assert write not in sql


def test_the_checks_run_in_a_read_only_transaction(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    def writes(*args: Any, **kwargs: Any) -> Any:
        SubmissionBatch.objects.create(
            submitted_by_application=scene.application, expected_size=1
        )
        return check_submission(*args, **kwargs)

    monkeypatch.setattr(partner_submissions, "check_submission", writes)
    application = scene.application

    with pytest.raises(DatabaseError, match="read-only transaction"):
        check_partner_bulk(
            application,
            [scene.payload()],
            resolver=shared_resolver(lambda: platform_player_resolver(application)),
        )

    assert not SubmissionBatch.objects.exists()
    # The block rolled back, so the connection may write again.
    SubmissionBatch.objects.create(
        submitted_by_application=application, expected_size=1
    )


def test_after_a_check_the_connection_may_write_again(scene: Scene) -> None:
    application = scene.application

    result = check_partner_bulk(
        application,
        [scene.payload()],
        resolver=shared_resolver(lambda: platform_player_resolver(application)),
    )

    assert [item.external_id for item in result.passed]
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_read_only")
        row = cursor.fetchone()
    assert row == ("off",)


def test_a_check_sends_no_celery_task(
    scene: Scene,
    comparison: tuple[list[Any], dict[str, str]],
    django_capture_on_commit_callbacks: Any,
) -> None:
    items, _repeats = comparison
    raw = scene.token()

    with (
        mock.patch.object(Task, "apply_async") as apply_async,
        mock.patch.object(Celery, "send_task") as send_task,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _check(scene, items, raw)

    assert response.status_code == 200, response.content
    apply_async.assert_not_called()
    send_task.assert_not_called()


# One duplicate lookup


def test_the_check_and_record_match_share_one_duplicate_lookup(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.matches import services

    imported = vars(partner_submissions)["check_duplicates"]
    assert imported is services.check_duplicates
    shared = services.check_duplicates
    calls: list[bool] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["may_confirm"])
        return shared(*args, **kwargs)

    monkeypatch.setattr(services, "check_duplicates", spy)
    monkeypatch.setattr(partner_submissions, "check_duplicates", spy)
    p = [PlayerFactory.create() for _ in range(4)]
    items = [_singles(scene, p[0], p[1]), _singles(scene, p[2], p[3])]
    raw = scene.token()

    assert _check(scene, items, raw).status_code == 200
    checked = list(calls)
    assert _bulk(scene, items, raw).status_code == 200

    # Two items each way; a batch never confirms, so neither may.
    assert checked == [False, False]
    assert calls == [False, False, False, False]
