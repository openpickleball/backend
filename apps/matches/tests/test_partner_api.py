"""The partner match endpoints at /api/v1/partner/matches (#32).

Requests go through Django's test client and the full middleware, with
made-up access tokens stored as django-oauth-toolkit stores them. Made-up
data only.
"""

import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from faker import Faker
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import api as matches_api
from apps.matches import workflow
from apps.matches.models import FlagReason, Match, MatchFlag, MatchFormat
from apps.matches.services import record_match
from apps.matches.submission_format import (
    MatchSubmissionIn,
    record_submission,
    resolve_submission,
)
from apps.matches.tests.factories import (
    MatchFactory,
    confirmed_by_duplicate,
    mark_confirmed,
    void_for_test,
)
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
_faker = Faker()

MATCHES = "/api/v1/partner/matches"
PLAYED_ON = date(2026, 6, 1)


def _token(application: PartnerApplication, scope: str) -> str:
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


def _headers(raw: str | None) -> dict[str, str]:
    return {} if raw is None else {"Authorization": f"Bearer {raw}"}


def _external_id() -> str:
    return f"made-up-{_faker.uuid4()}"


@dataclass
class Scene:
    """A verified Organizer out of its trial, its Event, a member who
    links players, an application it granted, and four adult Players."""

    organizer: Organizer
    event: Event
    member: User
    application: PartnerApplication
    players: list[Player]

    def token(self, scope: str = "matches:read matches:write") -> str:
        return _token(self.application, scope)

    def payload(self, **overrides: Any) -> dict[str, Any]:
        values: dict[str, Any] = {
            "external_id": _external_id(),
            "event": self.event.public_code,
            "played_on": PLAYED_ON.isoformat(),
            "format": "singles",
            "team_a": [{"code": self.players[0].public_code}],
            "team_b": [{"code": self.players[1].public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
        }
        values.update(overrides)
        return values

    def post(self, body: dict[str, Any], raw: str | None = None) -> "Response":
        return Client().post(
            MATCHES,
            body,
            content_type="application/json",
            headers=_headers(raw if raw is not None else self.token()),
        )

    def link(self, player: Player, platform_player_id: str) -> None:
        """A confirmed link from ``platform_player_id`` to ``player``."""
        links.create_link(
            self.member,
            self.organizer.pk,
            client_id=self.application.client_id,
            platform_player_id=platform_player_id,
            player_code=player.public_code,
        )
        links.confirm_link(
            self.member,
            self.organizer.pk,
            client_id=self.application.client_id,
            player_code=player.public_code,
            platform_player_id=platform_player_id,
        )


def _member_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


def _scene(*, trial: bool = False) -> Scene:
    organizer = verified_organizer(trial=trial)
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    return Scene(
        organizer=organizer,
        event=EventFactory.create(organizer=organizer),
        member=_member_of(organizer),
        application=application,
        players=[PlayerFactory.create() for _ in range(4)],
    )


@pytest.fixture
def scene() -> Scene:
    return _scene()


# POST /api/v1/partner/matches


def test_a_new_match_is_recorded_and_answers_201(scene: Scene) -> None:
    body = scene.payload()

    response = scene.post(body)

    assert response.status_code == 201
    data = response.json()
    match = Match.objects.get(public_code=data["code"])
    assert match.submitted_by_application_id == scene.application.pk
    assert match.external_id == body["external_id"]
    assert data["external_id"] == body["external_id"]
    assert data["status"] == "confirmed"
    assert data["held"] is False
    assert data["event"] == scene.event.public_code
    assert data["team_a"] == [
        {"code": scene.players[0].public_code, "platform_player_id": None}
    ]
    assert data["team_b"] == [
        {"code": scene.players[1].public_code, "platform_player_id": None}
    ]
    assert data["games"] == [{"number": 1, "team_a": 11, "team_b": 7}]
    assert AuditEvent.objects.filter(
        action=AuditAction.MATCH_CONFIRM,
        actor_application=scene.application,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    ).exists()


def test_a_match_of_an_organizer_in_its_trial_is_pending() -> None:
    trial = _scene(trial=True)

    response = trial.post(trial.payload())

    assert response.status_code == 201
    assert response.json()["status"] == "pending"


def test_a_self_report_the_app_confirmed_before_answers_200(scene: Scene) -> None:
    players = scene.players
    pending = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match

    confirmed_by_duplicate(pending, scene.application)

    response = scene.post(scene.payload())

    assert response.status_code == 200
    data = response.json()
    assert data["code"] == pending.public_code
    assert data["status"] == "confirmed"
    assert data["external_id"] == ""
    assert data["event"] is None
    pending.refresh_from_db()
    assert pending.submitted_by_application_id is None


def test_a_repeated_external_id_is_409_with_the_existing_code(scene: Scene) -> None:
    first = scene.post(scene.payload(external_id="made-up-repeat"))
    other_games = [{"team_a": 11, "team_b": 3}]

    response = scene.post(
        scene.payload(external_id="made-up-repeat", games=other_games)
    )

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"
    (item,) = response.json()["errors"]
    assert item["field"] == "external_id"
    assert item["code"] == "duplicate_external_id"
    assert item["existing_code"] == first.json()["code"]


def test_an_exact_duplicate_of_another_submitters_match_has_no_code(
    scene: Scene,
) -> None:
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )
    earlier_body = scene.payload()
    submission = MatchSubmissionIn.model_validate(earlier_body)
    earlier = record_submission(
        submission,
        resolve_submission(submission),
        submitted_by_application=other,
    ).match

    response = scene.post(scene.payload())

    assert response.status_code == 409
    (item,) = response.json()["errors"]
    assert item["code"] == "duplicate_match"
    assert "existing_code" not in item
    assert earlier.public_code not in response.content.decode()


def test_invalid_scores_get_a_structured_422(scene: Scene) -> None:
    response = scene.post(
        scene.payload(games=[{"team_a": 11, "team_b": 10}, {"team_a": 15, "team_b": 2}])
    )

    assert response.status_code == 422
    data = response.json()
    assert data["code"] == "validation_error"
    fields = [item["field"] for item in data["errors"]]
    assert fields
    assert all(field.startswith("body.games") for field in fields)
    assert not Match.objects.exists()


@pytest.mark.parametrize("event_code", ["E-0000-0000", "not-a-code"])
def test_an_unknown_event_is_the_only_issue(scene: Scene, event_code: str) -> None:
    body = scene.payload(
        event=event_code,
        club="C-0000-0000",
        team_a=[{"code": "P-0000-0000"}],
        team_b=[{"platform_player_id": "made-up-unknown"}],
    )

    response = scene.post(body)

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "body.event",
            "code": "unknown_event",
            "message": "No event has this OPEN Code.",
        }
    ]


def _not_granted(scene: Scene) -> Event:
    OrganizerApplicationGrant.objects.filter(application=scene.application).delete()
    return scene.event


def _unverified(scene: Scene) -> Event:
    verifier = scene.organizer.verified_by
    assert verifier is not None
    unverify_organizer(scene.organizer, actor=verifier)
    return scene.event


def _other_organizers(scene: Scene) -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


@pytest.mark.parametrize("refused", [_not_granted, _unverified, _other_organizers])
def test_a_refused_application_learns_nothing_about_the_codes(
    scene: Scene, refused: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver_calls: list[object] = []

    def resolver(application: object) -> Any:
        resolver_calls.append(application)
        raise AssertionError("resolved before the authority check")

    monkeypatch.setattr(matches_api, "platform_player_resolver", resolver)
    event = refused(scene)
    body = scene.payload(
        event=event.public_code,
        club="C-0000-0000",
        team_a=[{"code": "P-0000-0000"}],
        team_b=[{"platform_player_id": "made-up-unknown"}],
    )

    response = scene.post(body)

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert response.json()["errors"] == []
    assert resolver_calls == []
    assert not Match.objects.exists()


def test_a_club_that_never_granted_the_organizer_is_403(scene: Scene) -> None:
    response = scene.post(scene.payload(club=ClubFactory.create().public_code))

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_a_platform_player_id_resolves_through_a_confirmed_link(
    scene: Scene,
) -> None:
    scene.link(scene.players[1], "made-up-platform-1")

    response = scene.post(
        scene.payload(team_b=[{"platform_player_id": "made-up-platform-1"}])
    )

    assert response.status_code == 201
    assert response.json()["team_b"] == [
        {
            "code": scene.players[1].public_code,
            "platform_player_id": "made-up-platform-1",
        }
    ]


def test_an_unmapped_platform_player_id_is_named_by_its_place(
    scene: Scene,
) -> None:
    response = scene.post(
        scene.payload(team_b=[{"platform_player_id": "made-up-platform-2"}])
    )

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "body.team_b.0",
            "code": "unmapped_player",
            "message": (
                "No confirmed mapping links this platform player ID to an OPEN player."
            ),
        }
    ]
    assert "made-up-platform-2" not in response.content.decode()


def test_a_player_aged_13_to_17_is_named_like_an_adult(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    scene.link(minor, "made-up-platform-3")

    response = scene.post(
        scene.payload(team_b=[{"platform_player_id": "made-up-platform-3"}])
    )

    assert response.status_code == 201
    assert response.json()["team_b"] == [
        {"code": minor.public_code, "platform_player_id": "made-up-platform-3"}
    ]
    match = Match.objects.get(public_code=response.json()["code"])
    assert match.participants.filter(player=minor).exists()


# Auth on every operation


def _no_token(scene: Scene) -> str | None:
    return None


def _unapproved(scene: Scene) -> str | None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    return _token(application, "matches:read matches:write")


def _suspended(scene: Scene) -> str | None:
    raw = scene.token()
    scene.application.suspended_at = timezone.now()
    scene.application.save(update_fields=["suspended_at"])
    return raw


def _revoked(scene: Scene) -> str | None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    raw = _token(application, "matches:read matches:write")
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])
    return raw


def _post(scene: Scene, raw: str | None) -> "Response":
    return Client().post(
        MATCHES, scene.payload(), content_type="application/json", headers=_headers(raw)
    )


@pytest.mark.parametrize("token", [_no_token, _unapproved, _suspended, _revoked])
def test_post_refuses_a_missing_or_unusable_token_with_401(
    scene: Scene, token: Any
) -> None:
    response = _post(scene, token(scene))

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert "WWW-Authenticate" in response.headers
    assert not Match.objects.exists()


def test_post_needs_matches_write(scene: Scene) -> None:
    response = _post(scene, scene.token(Scope.MATCHES_READ))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert not Match.objects.exists()


def test_post_needs_matches_write_in_the_scope_set(scene: Scene) -> None:
    raw = scene.token()
    scene.application.scope_set = ScopeSet.READ_ONLY
    scene.application.save(update_fields=["scope_set"])

    response = _post(scene, raw)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


# GET /api/v1/partner/matches/{code} and GET /api/v1/partner/matches


def _get(url: str, raw: str | None, **params: Any) -> "Response":
    return Client().get(url, params, headers=_headers(raw))


def _submitted(scene: Scene, **overrides: Any) -> dict[str, Any]:
    response = scene.post(scene.payload(**overrides))
    assert response.status_code == 201, response.json()
    data: dict[str, Any] = response.json()
    return data


def _ref(scene: Scene, index: int) -> list[dict[str, str]]:
    """A team of one: the scene's Player at ``index``, by OPEN Code. A
    second match of other players is no possible duplicate of the first."""
    return [{"code": scene.players[index].public_code}]


def _match(code: str) -> Match:
    return Match.objects.get(public_code=code)


def test_reading_an_own_match_shows_it_as_submitted(scene: Scene) -> None:
    submitted = _submitted(scene)

    response = _get(f"{MATCHES}/{submitted['code']}", scene.token())

    assert response.status_code == 200
    assert response.json() == submitted


def test_other_matches_and_unknown_codes_get_the_same_404(scene: Scene) -> None:
    other_application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other_application
    )
    others = MatchFactory.create(
        by_application=True,
        submitted_by_application=other_application,
        event=scene.event,
    )
    account_match = MatchFactory.create()
    raw = scene.token()
    answers = [
        _get(f"{MATCHES}/{code}", raw)
        for code in (
            others.public_code,
            account_match.public_code,
            "M-0000-0000-0000",
            "not-a-code",
        )
    ]

    assert {answer.status_code for answer in answers} == {404}
    assert len({answer.content for answer in answers}) == 1


def test_the_list_holds_only_own_matches_newest_first(scene: Scene) -> None:
    first = _submitted(scene)
    second = _submitted(scene, games=[{"team_a": 11, "team_b": 3}])
    MatchFactory.create(by_application=True, event=scene.event)
    MatchFactory.create()

    response = _get(MATCHES, scene.token())

    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 2
    assert [item["code"] for item in data["items"]] == [
        second["code"],
        first["code"],
    ]


def test_the_list_is_paged(scene: Scene) -> None:
    for points in (1, 2, 3):
        _submitted(scene, games=[{"team_a": 11, "team_b": points}])
    raw = scene.token()

    page = _get(MATCHES, raw, limit=2, offset=1).json()
    too_many = _get(MATCHES, raw, limit=101)

    assert page["count"] == 3
    assert len(page["items"]) == 2
    assert too_many.status_code == 422


def test_filtering_by_external_ids(scene: Scene) -> None:
    one = _submitted(scene, external_id="made-up-one")
    _submitted(scene, external_id="made-up-two", games=[{"team_a": 11, "team_b": 2}])
    three = _submitted(
        scene, external_id="made-up-three", games=[{"team_a": 11, "team_b": 4}]
    )
    other_application = approved_application()
    MatchFactory.create(
        by_application=True,
        submitted_by_application=other_application,
        external_id="made-up-one",
    )

    data = _get(
        MATCHES, scene.token(), external_id=["made-up-one", "made-up-three"]
    ).json()

    assert {item["code"] for item in data["items"]} == {one["code"], three["code"]}
    assert data["count"] == 2


def test_more_than_100_external_ids_is_a_422_with_fixed_text(scene: Scene) -> None:
    ids = [f"made-up-{index}" for index in range(101)]

    response = _get(MATCHES, scene.token(), external_id=ids)

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"] == "query.external_id"
    assert item["message"] == "Enter at most 100 external IDs."
    assert "made-up-" not in response.content.decode()


def test_100_external_ids_are_accepted(scene: Scene) -> None:
    ids = [f"made-up-{index}" for index in range(100)]

    response = _get(MATCHES, scene.token(), external_id=ids)

    assert response.status_code == 200


def test_a_disputed_match_shows_its_status_and_filters_by_it(scene: Scene) -> None:
    disputed = _submitted(scene)
    _submitted(scene, games=[{"team_a": 11, "team_b": 2}])
    workflow.dispute_match(_match(disputed["code"]), actor=scene.players[0].account)
    raw = scene.token()

    one = _get(f"{MATCHES}/{disputed['code']}", raw).json()
    listed = _get(MATCHES, raw, status=["disputed"]).json()

    assert one["status"] == "disputed"
    assert [item["code"] for item in listed["items"]] == [disputed["code"]]


def test_a_voided_match_names_the_correction_its_application_made(
    scene: Scene,
) -> None:
    original = _submitted(scene, external_id="made-up-corrected")
    correction = workflow.edit_match(
        _match(original["code"]),
        actor=scene.application,
        format=MatchFormat.SINGLES,
        team_a=[scene.players[0]],
        team_b=[scene.players[1]],
        games=[(11, 5)],
        played_on=PLAYED_ON,
    )
    raw = scene.token()

    voided = _get(f"{MATCHES}/{original['code']}", raw).json()
    listed = _get(MATCHES, raw, external_id="made-up-corrected").json()
    by_status = _get(MATCHES, raw, status=["voided", "confirmed"]).json()

    assert original["correction"] is None
    assert voided["status"] == "voided"
    assert voided["correction"] == correction.public_code
    assert {item["code"] for item in listed["items"]} == {
        original["code"],
        correction.public_code,
    }
    assert by_status["count"] == 2


def test_a_correction_another_submitter_made_is_not_named(scene: Scene) -> None:
    original = _submitted(scene)
    stored = void_for_test(_match(original["code"]))
    MatchFactory.create(corrects=stored, event=scene.event)

    voided = _get(f"{MATCHES}/{original['code']}", scene.token()).json()

    assert voided["status"] == "voided"
    assert voided["correction"] is None


def test_a_held_match_shows_held_without_its_other_match(scene: Scene) -> None:
    held = _submitted(scene)
    _submitted(scene, team_a=_ref(scene, 2), team_b=_ref(scene, 3))
    other = mark_confirmed(MatchFactory.create())
    MatchFlag.objects.create(
        match=other,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=_match(held["code"]),
    )
    raw = scene.token()

    one = _get(f"{MATCHES}/{held['code']}", raw)
    listed = _get(MATCHES, raw, held="true").json()
    unheld = _get(MATCHES, raw, held="false").json()

    assert one.json()["held"] is True
    assert other.public_code not in one.content.decode()
    assert [item["code"] for item in listed["items"]] == [held["code"]]
    assert held["code"] not in {item["code"] for item in unheld["items"]}
    assert unheld["count"] == 1


def test_filters_combine(scene: Scene) -> None:
    disputed = _submitted(scene, external_id="made-up-a")
    _submitted(
        scene, external_id="made-up-b", team_a=_ref(scene, 2), team_b=_ref(scene, 3)
    )
    workflow.dispute_match(_match(disputed["code"]), actor=scene.players[0].account)

    data = _get(
        MATCHES,
        scene.token(),
        external_id=["made-up-a", "made-up-b"],
        status="disputed",
        held="false",
    ).json()

    assert [item["code"] for item in data["items"]] == [disputed["code"]]


def test_an_unknown_status_is_a_422(scene: Scene) -> None:
    response = _get(MATCHES, scene.token(), status="lost")

    assert response.status_code == 422


def test_reads_hide_players_partners_may_not_see(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    scene.link(minor, "made-up-platform-4")
    scene.link(scene.players[0], "made-up-platform-5")
    submitted = _submitted(
        scene,
        format="doubles",
        team_a=[
            {"platform_player_id": "made-up-platform-5"},
            {"code": scene.players[1].public_code},
        ],
        team_b=[
            {"platform_player_id": "made-up-platform-4"},
            {"code": scene.players[2].public_code},
        ],
        games=[{"team_a": 11, "team_b": 6}],
    )
    account = scene.players[1].account
    account.is_active = False
    account.save(update_fields=["is_active"])
    Player.objects.filter(pk=scene.players[2].pk).update(
        birth_year=None, birth_month=None
    )

    data = _get(f"{MATCHES}/{submitted['code']}", scene.token()).json()

    assert data["team_a"] == [
        {
            "code": scene.players[0].public_code,
            "platform_player_id": "made-up-platform-5",
        },
        {"code": None, "platform_player_id": None},
    ]
    # A player aged 13 to 17 is named like an adult (ADR 0123); a removed
    # birth year and month and an inactive Account are not.
    assert data["team_b"] == [
        {"code": minor.public_code, "platform_player_id": "made-up-platform-4"},
        {"code": None, "platform_player_id": None},
    ]
    assert "rating" not in _keys(data)


def test_a_match_read_for_a_minor_holds_no_personal_data(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    scene.link(minor, "made-up-platform-pd")
    submitted = _submitted(
        scene, team_b=[{"platform_player_id": "made-up-platform-pd"}]
    )

    response = _get(f"{MATCHES}/{submitted['code']}", scene.token())

    assert response.status_code == 200
    data = response.json()
    assert data["team_b"] == [
        {"code": minor.public_code, "platform_player_id": "made-up-platform-pd"}
    ]
    text = response.content.decode()
    for value in (minor.first_name, minor.last_name, minor.display_name):
        assert value not in text
    keys = _keys(data)
    for key in keys:
        for word in ("birth", "city", "region", "gender", "picture", "name"):
            assert word not in key


def _keys(data: dict[str, Any]) -> set[str]:
    players = [ref for team in ("team_a", "team_b") for ref in data[team]]
    return set(data) | {key for ref in players for key in ref}


def test_reads_stop_while_the_grant_is_removed(scene: Scene) -> None:
    # The owner's decision on ADR 0085 (#32): after an Organizer removes
    # its grant, the application no longer reads its submissions under
    # that Organizer. Giving the grant again restores the reads.
    submitted = _submitted(scene, external_id="made-up-granted")
    other = _scene()
    other.application = scene.application
    OrganizerApplicationGrantFactory.create(
        organizer=other.organizer, application=scene.application
    )
    kept = _submitted(other, external_id="made-up-kept")
    raw = scene.token()
    OrganizerApplicationGrant.objects.filter(
        organizer=scene.organizer, application=scene.application
    ).delete()

    single = _get(f"{MATCHES}/{submitted['code']}", raw)
    unknown = _get(f"{MATCHES}/M-0000-0000-0000", raw)
    listed = _get(MATCHES, raw).json()
    by_id = _get(MATCHES, raw, external_id=["made-up-granted", "made-up-kept"]).json()

    assert single.status_code == 404
    assert single.content == unknown.content
    assert [item["code"] for item in listed["items"]] == [kept["code"]]
    assert listed["count"] == 1
    assert [item["code"] for item in by_id["items"]] == [kept["code"]]

    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=scene.application
    )
    again = _get(f"{MATCHES}/{submitted['code']}", raw)

    assert again.status_code == 200
    assert again.json() == submitted
    assert _get(MATCHES, raw).json()["count"] == 2


def test_an_owned_application_reads_with_no_grant() -> None:
    organizer = verified_organizer()
    owned = approved_application(organizer=organizer)
    scene = Scene(
        organizer=organizer,
        event=EventFactory.create(organizer=organizer),
        member=_member_of(organizer),
        application=owned,
        players=[PlayerFactory.create() for _ in range(4)],
    )
    submitted = _submitted(scene)
    raw = scene.token()

    single = _get(f"{MATCHES}/{submitted['code']}", raw)
    listed = _get(MATCHES, raw).json()

    assert not OrganizerApplicationGrant.objects.filter(application=owned).exists()
    assert single.status_code == 200
    assert [item["code"] for item in listed["items"]] == [submitted["code"]]


def _moderator() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="players", codename="remove_underage_player"
        )
    )
    return account


def test_a_player_whose_birth_data_was_removed_is_not_named(scene: Scene) -> None:
    removed = scene.players[0]
    scene.link(removed, "made-up-platform-8")
    by_link = _submitted(scene, team_a=[{"platform_player_id": "made-up-platform-8"}])
    by_code = _submitted(
        scene,
        team_a=[{"code": removed.public_code}],
        team_b=_ref(scene, 2),
    )

    remove_underage_player(removed, moderator=_moderator())
    stored = Player.objects.get(pk=removed.pk)
    raw = scene.token()

    assert stored.birth_year is None
    assert stored.birth_month is None
    hidden = [{"code": None, "platform_player_id": None}]
    for submitted in (by_link, by_code):
        read = _get(f"{MATCHES}/{submitted['code']}", raw).json()
        assert read["team_a"] == hidden
    listed = _get(MATCHES, raw).json()
    assert all(item["team_a"] == hidden for item in listed["items"])
    # Removal also ends the Account and deletes its links, so the player
    # can no longer be submitted by code or by platform ID.
    after_code = scene.post(
        scene.payload(team_a=[{"code": removed.public_code}], team_b=_ref(scene, 3))
    )
    after_link = scene.post(
        scene.payload(
            team_a=[{"platform_player_id": "made-up-platform-8"}],
            team_b=_ref(scene, 3),
        )
    )
    assert after_code.status_code == 422
    assert after_code.json()["errors"][0]["field"] == "body.team_a.0"
    assert after_code.json()["errors"][0]["code"] == "unknown_player"
    assert after_link.status_code == 422
    assert after_link.json()["errors"][0]["code"] == "unmapped_player"
    assert "made-up-platform-8" not in after_link.content.decode()


@pytest.mark.parametrize("read", ["one", "list"])
def test_reads_need_matches_read_in_the_scope_set(scene: Scene, read: str) -> None:
    submitted = _submitted(scene)
    raw = scene.token()
    scene.application.scope_set = ScopeSet.READ_ONLY
    scene.application.save(update_fields=["scope_set"])
    url = f"{MATCHES}/{submitted['code']}" if read == "one" else MATCHES

    response = _get(url, raw)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert submitted["code"] not in response.content.decode()


def _query_count(scene: Scene, raw: str, url: str) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = _get(url, raw)
    assert response.status_code == 200
    return len(queries)


def test_the_reads_run_a_fixed_number_of_queries(scene: Scene) -> None:
    scene.link(scene.players[0], "made-up-platform-6")
    first = _submitted(scene, team_a=[{"platform_player_id": "made-up-platform-6"}])
    raw = scene.token()
    one_list = _query_count(scene, raw, MATCHES)
    one_single = _query_count(scene, raw, f"{MATCHES}/{first['code']}")
    for points in (2, 3):
        _submitted(
            scene,
            format="doubles",
            team_a=[
                {"platform_player_id": "made-up-platform-6"},
                {"code": scene.players[1].public_code},
            ],
            team_b=[
                {"code": scene.players[2].public_code},
                {"code": scene.players[3].public_code},
            ],
            games=[{"team_a": 11, "team_b": points}],
        )

    assert _query_count(scene, raw, MATCHES) == one_list
    assert _query_count(scene, raw, f"{MATCHES}/{first['code']}") == one_single


# Auth on the reads


def _read_one(scene: Scene, raw: str | None) -> "Response":
    return _get(f"{MATCHES}/M-0000-0000-0000", raw)


def _read_list(scene: Scene, raw: str | None) -> "Response":
    return _get(MATCHES, raw)


@pytest.mark.parametrize("read", [_read_one, _read_list])
@pytest.mark.parametrize("token", [_no_token, _unapproved, _suspended, _revoked])
def test_reads_refuse_a_missing_or_unusable_token_with_401(
    scene: Scene, read: Any, token: Any
) -> None:
    response = read(scene, token(scene))

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert "WWW-Authenticate" in response.headers


@pytest.mark.parametrize("read", [_read_one, _read_list])
def test_reads_need_matches_read(scene: Scene, read: Any) -> None:
    response = read(scene, scene.token(Scope.MATCHES_WRITE))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
