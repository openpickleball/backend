"""The data export holds the verification requests the Account submitted
(#372, ADR 0054 as amended).

Found through the request's create event with the Account as actor.
Other admins of the Organizer do not get them. Never the old statement,
the close reason, the closer, the check results, or the accepted level.
Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Permission

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import CheckState, MemberRole, Organizer
from apps.clubs.self_service import request_verification
from apps.clubs.services import verify_organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    OrganizerVerificationRequestFactory,
    request_form,
)
from apps.exports.builder import build_export
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

CLOSE_REASON = "Planted close reason Quillmere"
STATEMENT = "Planted old statement Quillmere"
TOKEN = "planted-domain-token-quillmere"
NOTE = "Made-up note for the export."


def _admin(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _moderator() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(Permission.objects.get(codename="verify_organizer"))
    return User.objects.get(pk=account.pk)


def _export(account: User) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(build_export(account).model_dump_json())
    return loaded


def test_the_submitter_gets_their_request_and_no_one_else_does() -> None:
    organizer = OrganizerFactory.create()
    submitter = _admin(organizer)
    other_admin = _admin(organizer)
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    made = request_verification(
        organizer.pk,
        actor=submitter,
        form=request_form(
            website="https://example.com/made-up-export",
            submission_method="platform",
            platform_name="Made-up Bracket App",
            club_codes=(club.public_code,),
            note=NOTE,
        ),
    )
    made.domain_token = TOKEN
    made.domain_check = CheckState.PASSED
    made.save(update_fields=["domain_token", "domain_check"])
    verify_organizer(
        organizer, actor=_moderator(), reason=CLOSE_REASON, evidence_level="basic"
    )

    data = _export(submitter)
    text = json.dumps(data)

    assert data["organizer_verification_requests"] == [
        {
            "organizer": organizer.public_code,
            "website": "https://example.com/made-up-export",
            "event_links": ["https://example.com/made-up-ladder/events"],
            "events_per_month": 4,
            "matches_per_month": 60,
            "submission_method": "platform",
            "platform_name": "Made-up Bracket App",
            "clubs": [club.public_code],
            "note": NOTE,
            "attests_honest_results": True,
            "attests_no_players_under_13": True,
            "attests_void_and_unverify": True,
            "status": "closed",
            "created_at": data["organizer_verification_requests"][0]["created_at"],
            "closed_at": data["organizer_verification_requests"][0]["closed_at"],
        }
    ]
    assert data["organizer_verification_requests"][0]["closed_at"] is not None
    assert CLOSE_REASON not in text
    assert TOKEN not in text
    assert "accepted_evidence_level" not in text
    assert _export(other_admin)["organizer_verification_requests"] == []


def test_an_open_request_shows_open_and_never_the_old_statement() -> None:
    organizer = OrganizerFactory.create()
    submitter = _admin(organizer)
    request_verification(organizer.pk, actor=submitter, form=request_form())

    (entry,) = _export(submitter)["organizer_verification_requests"]

    assert entry["status"] == "open"
    assert entry["closed_at"] is None


def test_a_request_with_no_create_event_is_not_exported() -> None:
    organizer = OrganizerFactory.create()
    submitter = _admin(organizer)
    OrganizerVerificationRequestFactory.create(organizer=organizer, statement=STATEMENT)

    data = _export(submitter)

    assert data["organizer_verification_requests"] == []
    assert STATEMENT not in json.dumps(data)
