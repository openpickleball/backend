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
from django.test import Client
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
from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.submission_format import (
    MatchSubmissionIn,
    record_submission,
    resolve_submission,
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
        target_object_id=str(match.pk),
    ).exists()


def test_a_match_of_an_organizer_in_its_trial_is_pending() -> None:
    trial = _scene(trial=True)

    response = trial.post(trial.payload())

    assert response.status_code == 201
    assert response.json()["status"] == "pending"


def test_confirming_a_pending_self_report_answers_200(scene: Scene) -> None:
    players = scene.players
    pending = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match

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


def test_a_player_aged_13_to_17_is_recorded_but_not_named(scene: Scene) -> None:
    minor = PlayerFactory.create(minor=True)
    scene.link(minor, "made-up-platform-3")

    response = scene.post(
        scene.payload(team_b=[{"platform_player_id": "made-up-platform-3"}])
    )

    assert response.status_code == 201
    assert response.json()["team_b"] == [{"code": None, "platform_player_id": None}]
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
