"""``manage.py sandbox_setup`` (#74, ADR 0114).

It refuses unless the deployment is a sandbox (``OPEN_SANDBOX`` and DEBUG
on), and writes nothing then. In a sandbox it seeds one fixed, made-up
data set with plain model and service code, prints the published sandbox
credentials and the OPEN Codes, and writes nothing on a second run.
"""

import base64
from collections.abc import Iterator
from io import StringIO
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from django.utils import timezone

from apps.clubs.models import Club, MemberRole, Organizer, OrganizerMember
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.permissions import has_direct_authority
from apps.matches.services import earliest_played_on
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.scopes import SCOPE_SETS, ScopeSet
from apps.platform_links.models import PlatformPlayerLink
from apps.players.age import ADULT_AGE, age_limit_date, age_on
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners, shared_with_partners
from apps.ratings.models import RatingState
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

SANDBOX = {"OPEN_SANDBOX": True, "DEBUG": True}


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


def _counts() -> dict[str, int]:
    return {
        "accounts": get_user_model().objects.count(),
        "players": Player.objects.count(),
        "organizers": Organizer.objects.count(),
        "events": Event.objects.count(),
        "applications": PartnerApplication.objects.count(),
        "links": PlatformPlayerLink.objects.count(),
        "matches": Match.objects.count(),
        "ratings": RatingState.objects.count(),
    }


@pytest.fixture
def sandbox() -> Iterator[None]:
    with override_settings(**SANDBOX):
        yield


@pytest.fixture
def seeded(sandbox: None) -> str:
    return _setup()


# Refusals.


@override_settings(OPEN_SANDBOX=False, DEBUG=True)
def test_refuses_outside_a_sandbox_and_writes_nothing() -> None:
    with pytest.raises(CommandError, match="OPEN_SANDBOX"):
        _setup()
    assert set(_counts().values()) == {0}


@override_settings(OPEN_SANDBOX=True, DEBUG=False)
def test_refuses_with_debug_off_and_writes_nothing() -> None:
    with pytest.raises(CommandError, match="DJANGO_DEBUG"):
        _setup()
    assert set(_counts().values()) == {0}


# The seeded data set.


def test_the_application_is_approved_with_every_scope(seeded: str) -> None:
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)

    assert application.is_sandbox is True
    assert application.is_approved is True
    assert application.scope_set == ScopeSet.SUBMITTER
    assert application.client_type == PartnerApplication.CLIENT_CONFIDENTIAL
    assert (
        application.authorization_grant_type
        == PartnerApplication.GRANT_CLIENT_CREDENTIALS
    )
    # Stored hashed, never as plain text.
    assert application.client_secret != seed.SANDBOX_CLIENT_SECRET


def test_the_application_may_submit_directly(seeded: str) -> None:
    """A completed approval, as two moderators would leave it (#561)."""
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)

    assert application.direct_approved_at is not None
    assert application.direct_approved_by_id is not None
    assert application.direct_first_approved_at is None
    assert application.direct_first_approved_by_id is None
    assert has_direct_authority(application) is True
    # It acts only in a sandbox deployment (ADR 0114).
    with override_settings(OPEN_SANDBOX=False):
        assert has_direct_authority(application) is False


def test_the_owner_administers_the_verified_organizer(seeded: str) -> None:
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    organizer = application.organizer
    assert organizer is not None
    owner = application.user
    assert owner is not None

    assert organizer.verified_at is not None
    assert organizer.trial_ended_at is not None
    assert owner.email.endswith("@sandbox.invalid")
    assert not owner.has_usable_password()
    assert OrganizerMember.objects.filter(
        organizer=organizer, account=owner, role=MemberRole.ADMIN
    ).exists()
    assert Event.objects.filter(organizer=organizer).count() == 1


def test_every_player_has_a_confirmed_link(seeded: str) -> None:
    links = PlatformPlayerLink.objects.filter(
        application__client_id=seed.SANDBOX_CLIENT_ID
    ).select_related("player__account")

    assert sorted(link.platform_player_id for link in links) == sorted(
        player.platform_player_id for player in seed.SANDBOX_PLAYERS
    )
    assert all(link.confirmed_at is not None for link in links)
    assert all(link.player.account.email.endswith("@sandbox.invalid") for link in links)
    # Each player signs in with the published password (#597).
    assert all(
        link.player.account.check_password(seed.SANDBOX_PLAYER_PASSWORD)
        for link in links
    )


def test_the_players_are_the_fixed_made_up_set(seeded: str) -> None:
    by_id = {
        link.platform_player_id: link.player
        for link in PlatformPlayerLink.objects.select_related(
            "player__account", "player__privacy"
        )
    }
    adults = [
        spec for spec in seed.SANDBOX_PLAYERS if spec.kind == seed.PlayerKind.SHARED
    ]
    assert len(adults) >= 8
    for spec in seed.SANDBOX_PLAYERS:
        player = by_id[spec.platform_player_id]
        assert (player.first_name, player.last_name) == (
            spec.first_name,
            spec.last_name,
        )
        age = age_on(player.birth_year, player.birth_month, age_limit_date())
        # Every seeded Player is shared with partners: a player aged 13 to
        # 17 like an adult (ADR 0123).
        assert shared_with_partners(player) is True
        assert ratings_shared_with_partners(player) is True
        if spec.kind == seed.PlayerKind.AGED_13_TO_17:
            assert age == 15
            # The before-18 default name format: "First L."
            assert player.display_name == f"{spec.first_name} {spec.last_name[0]}."
        else:
            assert age >= ADULT_AGE


def test_the_matches_were_submitted_by_the_application(seeded: str) -> None:
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    matches = Match.objects.filter(submitted_by_application=application)

    assert matches.count() == Match.objects.count() > 0
    assert all(match.external_id.startswith("sandbox-seed-") for match in matches)
    assert all(match.event_id is not None for match in matches)
    assert {match.format for match in matches} == {
        MatchFormat.SINGLES,
        MatchFormat.DOUBLES,
    }
    statuses = [match.status for match in matches]
    assert statuses.count(MatchStatus.DISPUTED) == 1
    assert statuses.count(MatchStatus.VOIDED) == 1
    assert statuses.count(MatchStatus.CONFIRMED) == len(statuses) - 2


def test_the_matches_stay_within_the_age_limit_past_midnight(sandbox: None) -> None:
    """A run that crosses midnight UTC still records every match, so each
    was played at least a day inside the 30-day limit (#594)."""
    # Read before the seed: the test itself may cross midnight.
    oldest = earliest_played_on(timezone.localdate())
    _setup()

    assert all(match.played_on > oldest for match in Match.objects.all())


def test_ratings_are_computed_before_the_command_returns(seeded: str) -> None:
    rated = set(RatingState.objects.values_list("player_id", flat=True))
    shared = [
        spec for spec in seed.SANDBOX_PLAYERS if spec.kind == seed.PlayerKind.SHARED
    ]
    linked = dict(
        PlatformPlayerLink.objects.values_list("platform_player_id", "player_id")
    )

    assert {linked[spec.platform_player_id] for spec in shared} <= rated


def test_the_output_names_the_credentials_and_codes(seeded: str) -> None:
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    organizer = application.organizer
    assert organizer is not None
    event = Event.objects.get(organizer=organizer)

    assert seed.SANDBOX_CLIENT_ID in seeded
    assert seed.SANDBOX_CLIENT_SECRET in seeded
    assert "http://localhost:8000" in seeded
    assert organizer.public_code in seeded
    assert event.public_code in seeded
    for scope in SCOPE_SETS[ScopeSet.SUBMITTER]:
        assert scope.value in seeded
    for link in PlatformPlayerLink.objects.select_related("player"):
        line = next(
            line
            for line in seeded.splitlines()
            if link.platform_player_id + " " in line
        )
        assert link.player.public_code in line
    assert "aged 13 to 17" in seeded
    assert "not shared" not in seeded
    assert "under 18" not in seeded


# A second run.


def test_a_second_run_writes_nothing_and_prints_the_same(seeded: str) -> None:
    before = _counts()

    again = _setup()

    assert _counts() == before
    # Only the first line differs: it says nothing was written.
    assert again.splitlines()[1:] == seeded.splitlines()[1:]
    assert seeded.splitlines()[0] == "Seeded the OPEN partner sandbox."
    assert "Nothing was written" in again.splitlines()[0]


# Using it.


def test_the_printed_credentials_get_a_token_with_every_scope(seeded: str) -> None:
    every = sorted(scope.value for scope in SCOPE_SETS[ScopeSet.SUBMITTER])
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()

    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": " ".join(every)},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )

    assert response.status_code == 200, response.content
    assert sorted(response.json()["scope"].split()) == every
    token = response.json()["access_token"]
    listed = Client().get(
        "/api/v1/partner/matches", headers={"Authorization": f"Bearer {token}"}
    )
    assert listed.status_code == 200, listed.content
    assert listed.json()["items"]


def _partner(seeded: str, scope: str = "ratings:read") -> Client:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": scope},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )
    assert response.status_code == 200, response.content
    return Client(
        headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    )


def _code(platform_player_id: str) -> str:
    return (
        PlatformPlayerLink.objects.select_related("player")
        .get(platform_player_id=platform_player_id)
        .player.public_code
    )


def test_the_partner_api_shows_the_player_aged_15_like_an_adult(
    seeded: str,
) -> None:
    partner = _partner(seeded)
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    assert application.organizer is not None

    shown = partner.get(f"/api/v1/partner/players/{_code('sandbox-player-1')}/ratings")
    aged_15 = partner.get(
        f"/api/v1/partner/players/{_code('sandbox-player-9')}/ratings"
    )
    lookup = partner.post(
        "/api/v1/partner/ratings/lookup",
        {
            "organizer": application.organizer.public_code,
            "platform_player_id": [
                "sandbox-player-1",
                "sandbox-player-9",
                "sandbox-player-unlinked",
            ],
        },
        content_type="application/json",
    )

    assert shown.status_code == 200, shown.content
    assert aged_15.status_code == 200, aged_15.content
    assert lookup.status_code == 200, lookup.content
    found = {
        result["platform_player_id"]: result["found"]
        for result in lookup.json()["results"]
    }
    assert found == {
        "sandbox-player-1": True,
        "sandbox-player-9": True,
        "sandbox-player-unlinked": False,
    }


def _direct_body(**overrides: Any) -> dict[str, Any]:
    """A match with no Event between two seeded players, by OPEN Code."""
    body: dict[str, Any] = {
        "external_id": "made-up-direct-1",
        "match_type": "league",
        "played_on": timezone.localdate().isoformat(),
        "format": "singles",
        "team_a": [{"code": _code("sandbox-player-1")}],
        "team_b": [{"code": _code("sandbox-player-2")}],
        "games": [{"team_a": 11, "team_b": 7}],
    }
    return {**body, **overrides}


def _submit(partner: Client, body: dict[str, Any]) -> Any:
    return partner.post(
        "/api/v1/partner/matches", body, content_type="application/json"
    )


def test_the_sandbox_takes_a_direct_match_by_open_code(seeded: str) -> None:
    response = _submit(_partner(seeded, "matches:write"), _direct_body())

    assert response.status_code == 201, response.content
    assert response.json()["event"] is None
    assert response.json()["match_type"] == "league"
    assert response.json()["status"] == MatchStatus.PENDING


def test_a_seeded_platform_id_finds_no_one_on_a_direct_match(seeded: str) -> None:
    """The seeded links are the Organizer's, which count for its Events."""
    body = _direct_body(team_b=[{"platform_player_id": "sandbox-player-2"}])

    response = _submit(_partner(seeded, "matches:write"), body)

    assert response.status_code == 422, response.content
    assert [(item["field"], item["code"]) for item in response.json()["errors"]] == [
        ("body.team_b.0", "unmapped_player")
    ]


def test_a_forgotten_event_asks_for_a_match_type(seeded: str) -> None:
    body = _direct_body()
    del body["match_type"]

    response = _submit(_partner(seeded, "matches:write"), body)

    assert response.status_code == 422, response.content
    assert [(item["field"], item["code"]) for item in response.json()["errors"]] == [
        ("body.match_type", "match_type_required")
    ]


def _club_code() -> str:
    return Club.objects.get(name=seed.CLUB_NAME).public_code


def test_the_setup_prints_the_club_that_grants_the_application(seeded: str) -> None:
    grant = ClubApplicationGrant.objects.get()

    assert grant.club.public_code == _club_code()
    assert grant.application.client_id == seed.SANDBOX_CLIENT_ID
    assert f"Club code:      {_club_code()}\n" in seeded


def test_the_sandbox_takes_a_direct_match_that_names_its_club(seeded: str) -> None:
    response = _submit(
        _partner(seeded, "matches:write"), _direct_body(club=_club_code())
    )

    assert response.status_code == 201, response.content
    assert response.json()["club"] == _club_code()


def test_a_direct_match_with_another_club_is_forbidden(seeded: str) -> None:
    other = Club.objects.create(name="Made-up Other Club")

    response = _submit(
        _partner(seeded, "matches:write"), _direct_body(club=other.public_code)
    )

    assert response.status_code == 403, response.content
    assert response.json()["code"] == "forbidden"


def test_a_forgotten_event_with_the_granting_club_asks_for_a_match_type(
    seeded: str,
) -> None:
    body = _direct_body(club=_club_code())
    del body["match_type"]

    response = _submit(_partner(seeded, "matches:write"), body)

    assert response.status_code == 422, response.content
    assert [(item["field"], item["code"]) for item in response.json()["errors"]] == [
        ("body.match_type", "match_type_required")
    ]


def test_a_forgotten_event_with_a_seeded_platform_id_names_the_player(
    seeded: str,
) -> None:
    body = _direct_body(team_b=[{"platform_player_id": "sandbox-player-2"}])
    del body["match_type"]

    response = _submit(_partner(seeded, "matches:write"), body)

    assert response.status_code == 422, response.content
    assert [(item["field"], item["code"]) for item in response.json()["errors"]] == [
        ("body.team_b.0", "unmapped_player")
    ]


def test_the_same_direct_match_again_names_the_external_id(seeded: str) -> None:
    partner = _partner(seeded, "matches:write")
    assert _submit(partner, _direct_body()).status_code == 201

    response = _submit(partner, _direct_body())

    assert response.status_code == 409, response.content
    assert [(item["field"], item["code"]) for item in response.json()["errors"]] == [
        ("external_id", "duplicate_external_id")
    ]
