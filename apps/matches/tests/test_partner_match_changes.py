"""A partner corrects and voids its own matches (#33).

``PATCH /api/v1/partner/matches/{code}`` corrects a match through
``workflow.edit_match``: the old match is voided and a Correction with a
new OPEN Code references it. ``DELETE`` voids it through
``workflow.void_match``. Only the application that submitted the match,
while it still acts for the Event's Organizer, reaches either; anyone
else gets the unknown-code 404. Made-up data only.
"""

import json
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.test import Client

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import end_trial_for_test
from apps.matches.models import Match, MatchStatus
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import SignalLog
from apps.matches.tests.test_partner_api import (
    MATCHES,
    PLAYED_ON,
    Scene,
    _headers,
    _revoked,
    _scene,
    _suspended,
    _token,
    _unapproved,
)
from apps.matches.workflow import dispute_match
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

REASON = "Made-up reason for a test."
REASON_REQUIRED = "Give a reason for the dispute outcome."
REASON_REFUSED = "Only an organizer settling a dispute may give a reason."


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _url(code: str) -> str:
    return f"{MATCHES}/{code}"


def _submit(scene: Scene, **overrides: Any) -> Match:
    response = scene.post(scene.payload(**overrides))
    assert response.status_code == 201, response.content
    return Match.objects.get(public_code=response.json()["code"])


def _correction(scene: Scene, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": scene.players[0].public_code}],
        "team_b": [{"code": scene.players[2].public_code}],
        "games": [{"team_a": 11, "team_b": 9}],
    }
    values.update(overrides)
    return values


def _patch(code: str, body: Any, raw: str) -> "Response":
    return Client().patch(
        _url(code),
        json.dumps(body),
        content_type="application/json",
        headers=_headers(raw),
    )


def _delete(code: str, raw: str | None, body: Any = None) -> "Response":
    if body is None:
        return Client().delete(_url(code), headers=_headers(raw))
    return Client().delete(
        _url(code),
        json.dumps(body),
        content_type="application/json",
        headers=_headers(raw),
    )


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _audits(match: Match, action: AuditAction) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
            action=action,
        )
    )


def _disputed(scene: Scene) -> Match:
    match = _submit(scene)
    return dispute_match(match, actor=scene.players[0].account)


# PATCH: correct a match


def test_a_correction_answers_200_with_the_new_match(
    scene: Scene, signals: SignalLog
) -> None:
    match = _submit(scene)
    raw = scene.token()
    signals.changed.clear()

    response = _patch(match.public_code, _correction(scene), raw)

    assert response.status_code == 200, response.content
    data = response.json()
    assert data["code"] != match.public_code
    corrected = Match.objects.get(public_code=data["code"])
    assert corrected.corrects_id == match.pk
    assert corrected.submitted_by_application_id == scene.application.pk
    assert corrected.external_id == match.external_id
    assert data["status"] == "confirmed"
    assert data["external_id"] == match.external_id
    assert data["event"] == scene.event.public_code
    assert data["team_b"] == [
        {"code": scene.players[2].public_code, "platform_player_id": None}
    ]
    assert data["games"] == [{"number": 1, "team_a": 11, "team_b": 9}]
    assert _status(match) == MatchStatus.VOIDED
    [audit] = _audits(match, AuditAction.MATCH_EDIT)
    assert audit.actor_application == scene.application
    assert audit.before == {"status": MatchStatus.CONFIRMED}
    assert audit.after == {
        "status": MatchStatus.VOIDED,
        "corrected_by": corrected.public_code,
    }
    assert signals.changes(match) == [MatchChange.EDIT]

    old = Client().get(_url(match.public_code), headers=_headers(raw))
    assert old.status_code == 200
    assert old.json()["status"] == "voided"
    assert old.json()["correction"] == corrected.public_code


def test_a_correction_keeps_the_left_out_fields_of_the_stored_match(
    scene: Scene,
) -> None:
    match = _submit(
        scene,
        location="Made-up Courts",
        event_label="Made-up Open",
        bracket_label="Made-up bracket",
        scoring_type="rally",
        game_target=15,
        games=[{"team_a": 15, "team_b": 9}],
    )

    response = _patch(
        match.public_code,
        _correction(scene, games=[{"team_a": 15, "team_b": 12}]),
        scene.token(),
    )

    assert response.status_code == 200, response.content
    data = response.json()
    assert data["location"] == "Made-up Courts"
    assert data["event_label"] == "Made-up Open"
    assert data["bracket_label"] == "Made-up bracket"
    assert data["scoring_type"] == "rally"
    assert data["game_target"] == 15


def test_a_correction_may_change_the_optional_fields(scene: Scene) -> None:
    match = _submit(scene, location="Made-up Courts")

    response = _patch(
        match.public_code,
        _correction(scene, location="Made-up Park", event_label="Made-up Cup"),
        scene.token(),
    )

    assert response.status_code == 200, response.content
    assert response.json()["location"] == "Made-up Park"
    assert response.json()["event_label"] == "Made-up Cup"


def test_invalid_games_get_422_under_body(scene: Scene) -> None:
    match = _submit(scene)

    response = _patch(
        match.public_code,
        _correction(scene, games=[{"team_a": 11, "team_b": 10}]),
        scene.token(),
    )

    assert response.status_code == 422
    fields = [error["field"] for error in response.json()["errors"]]
    assert fields
    assert all(field.startswith("body.games") for field in fields)
    assert _status(match) == MatchStatus.CONFIRMED


def test_an_unmapped_platform_player_gets_422(scene: Scene) -> None:
    match = _submit(scene)

    response = _patch(
        match.public_code,
        _correction(scene, team_b=[{"platform_player_id": "made-up-unlinked"}]),
        scene.token(),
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
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_linked_platform_player_resolves(scene: Scene) -> None:
    match = _submit(scene)
    scene.link(scene.players[3], "made-up-platform-9")

    response = _patch(
        match.public_code,
        _correction(scene, team_b=[{"platform_player_id": "made-up-platform-9"}]),
        scene.token(),
    )

    assert response.status_code == 200, response.content
    assert response.json()["team_b"] == [
        {
            "code": scene.players[3].public_code,
            "platform_player_id": "made-up-platform-9",
        }
    ]


def test_a_correction_onto_another_match_is_a_duplicate_409(scene: Scene) -> None:
    other = _submit(
        scene,
        team_b=[{"code": scene.players[2].public_code}],
        games=[{"team_a": 11, "team_b": 9}],
    )
    match = _submit(scene)

    response = _patch(match.public_code, _correction(scene), scene.token())

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"
    assert response.json()["errors"][0]["existing_code"] == other.public_code
    assert _status(match) == MatchStatus.CONFIRMED


# DELETE: void a match


def test_a_void_answers_204_and_keeps_the_row(scene: Scene, signals: SignalLog) -> None:
    match = _submit(scene)
    raw = scene.token()
    signals.changed.clear()

    response = _delete(match.public_code, raw)

    assert response.status_code == 204
    assert response.content == b""
    assert _status(match) == MatchStatus.VOIDED
    assert signals.changes(match) == [MatchChange.VOID]
    [audit] = _audits(match, AuditAction.MATCH_VOID)
    assert audit.actor_application == scene.application
    assert audit.before == {"status": MatchStatus.CONFIRMED}
    assert audit.after == {"status": MatchStatus.VOIDED}
    old = Client().get(_url(match.public_code), headers=_headers(raw))
    assert old.json()["status"] == "voided"


def test_a_void_with_an_empty_body_works(scene: Scene) -> None:
    match = _submit(scene)

    response = _delete(match.public_code, scene.token(), body={})

    assert response.status_code == 204
    assert _status(match) == MatchStatus.VOIDED


def test_a_voided_match_gets_409(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token()
    assert _delete(match.public_code, raw).status_code == 204

    response = _delete(match.public_code, raw)
    patched = _patch(match.public_code, _correction(scene), raw)

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"
    assert patched.status_code == 409
    assert len(_audits(match, AuditAction.MATCH_VOID)) == 1


def _refused_external_id(response: "Response") -> str:
    """The code a repeated external ID names, after checking the refusal."""
    assert response.status_code == 409, response.content
    data = response.json()
    assert data["code"] == "duplicate_match"
    [item] = data["errors"]
    assert item["field"] == "external_id"
    assert item["code"] == "duplicate_external_id"
    code: str = item["existing_code"]
    return code


def test_a_voided_match_keeps_its_external_id(scene: Scene) -> None:
    """What docs/partners/match-payload.md tells partners to expect (#906)."""
    raw = scene.token()
    body = scene.payload()
    first = scene.post(body, raw)
    assert first.status_code == 201, first.content
    voided_code = first.json()["code"]
    assert _delete(voided_code, raw).status_code == 204

    # The ID stays used, and the refusal names the voided match.
    assert _refused_external_id(scene.post(body, raw)) == voided_code
    assert Match.objects.count() == 1
    read = Client().get(_url(voided_code), headers=_headers(raw))
    assert read.json()["status"] == "voided"

    # The void cannot be undone by a correction.
    patched = _patch(voided_code, _correction(scene), raw)
    assert patched.status_code == 409
    assert patched.json()["code"] == "conflict"

    # The same result under a new ID is a new match that counts.
    again = scene.payload(external_id=f"{body['external_id']}-again")
    second = scene.post(again, raw)
    assert second.status_code == 201, second.content
    assert second.json()["code"] != voided_code
    assert second.json()["status"] == "confirmed"
    assert second.json()["held"] is False

    # The old ID never points to the replacement.
    assert _refused_external_id(scene.post(body, raw)) == voided_code

    # A correction that is not voided is named before the match it replaced.
    corrected = _patch(second.json()["code"], _correction(scene), raw)
    assert corrected.status_code == 200, corrected.content
    assert _refused_external_id(scene.post(again, raw)) == corrected.json()["code"]


def test_a_disputed_match_voided_and_sent_again_counts_at_once(scene: Scene) -> None:
    """Why docs/partners/match-payload.md says not to do this (#906)."""
    raw = scene.token()
    body = scene.payload()
    first = scene.post(body, raw)
    assert first.status_code == 201, first.content
    assert first.json()["status"] == "confirmed"
    code = first.json()["code"]
    match = Match.objects.get(public_code=code)
    dispute_match(match, actor=scene.players[0].account)
    assert _delete(code, raw, body={"reason": REASON}).status_code == 204
    assert _status(match) == MatchStatus.VOIDED

    again = scene.payload(external_id=f"{body['external_id']}-again")
    second = scene.post(again, raw)

    assert second.status_code == 201, second.content
    assert second.json()["code"] != code
    assert second.json()["status"] == "confirmed"
    assert second.json()["held"] is False


def test_a_reason_on_a_match_that_is_not_disputed_gets_422(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token()

    voided = _delete(match.public_code, raw, body={"reason": REASON})
    corrected = _patch(match.public_code, _correction(scene, reason=REASON), raw)

    for response in (voided, corrected):
        assert response.status_code == 422
        assert response.json()["errors"] == [
            {
                "field": "body.reason",
                "code": "reason_refused",
                "message": REASON_REFUSED,
            }
        ]
    assert _status(match) == MatchStatus.CONFIRMED
    assert Match.objects.count() == 1


# A disputed match


def test_a_disputed_match_is_voided_with_a_reason(scene: Scene) -> None:
    match = _disputed(scene)

    response = _delete(match.public_code, scene.token(), body={"reason": REASON})

    assert response.status_code == 204
    assert _status(match) == MatchStatus.VOIDED
    [audit] = _audits(match, AuditAction.DISPUTE_OUTCOME)
    assert audit.reason == REASON
    assert audit.actor_application == scene.application


def test_a_disputed_match_is_corrected_with_a_reason(scene: Scene) -> None:
    match = _disputed(scene)

    response = _patch(
        match.public_code, _correction(scene, reason=REASON), scene.token()
    )

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "confirmed"
    [audit] = _audits(match, AuditAction.MATCH_EDIT)
    assert audit.reason == REASON


def test_a_disputed_match_needs_a_reason(scene: Scene) -> None:
    match = _disputed(scene)
    raw = scene.token()

    voided = _delete(match.public_code, raw)
    corrected = _patch(match.public_code, _correction(scene), raw)

    for response in (voided, corrected):
        assert response.status_code == 422
        assert response.json()["errors"] == [
            {
                "field": "body.reason",
                "code": "reason_required",
                "message": REASON_REQUIRED,
            }
        ]
    assert _status(match) == MatchStatus.DISPUTED


@pytest.mark.parametrize("reason", [None, REASON])
def test_a_disputed_match_of_an_organizer_in_its_trial_gets_409(
    reason: str | None,
) -> None:
    trial = _scene(trial=True)
    match = _disputed(trial)
    raw = trial.token()
    body = {} if reason is None else {"reason": reason}

    voided = _delete(match.public_code, raw, body=body)
    corrected = _patch(match.public_code, _correction(trial, **body), raw)

    assert voided.status_code == 409
    assert voided.json()["code"] == "conflict"
    assert corrected.status_code == 409
    assert corrected.json()["code"] == "conflict"
    assert _status(match) == MatchStatus.DISPUTED


def test_a_disputed_trial_match_after_the_trial_ended_gets_409() -> None:
    trial = _scene(trial=True)
    match = _disputed(trial)
    assert Match.objects.get(pk=match.pk).organizer_trial
    end_trial_for_test(trial.organizer)
    raw = trial.token()
    events = AuditEvent.objects.count()

    voided = _delete(match.public_code, raw, body={"reason": REASON})
    corrected = _patch(match.public_code, _correction(trial, reason=REASON), raw)

    assert voided.status_code == 409
    assert voided.json()["code"] == "conflict"
    assert corrected.status_code == 409
    assert corrected.json()["code"] == "conflict"
    assert _status(match) == MatchStatus.DISPUTED
    assert AuditEvent.objects.count() == events


# Refusals: the same 404 for every match the application may not change


def _counts() -> tuple[int, int]:
    return Match.objects.count(), AuditEvent.objects.count()


def _refused_both_ways(scene: Scene, code: str, raw: str) -> None:
    before = _counts()
    patched = _patch(code, _correction(scene), raw)
    deleted = _delete(code, raw)
    for response in (patched, deleted):
        assert response.status_code == 404, response.content
        assert response.json()["code"] == "not_found"
    assert _counts() == before


def test_another_applications_match_is_404(scene: Scene) -> None:
    match = _submit(scene)
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )

    _refused_both_ways(scene, match.public_code, _token(other, "matches:write"))
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_match_after_the_grant_is_removed_is_404(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token()
    OrganizerApplicationGrant.objects.filter(application=scene.application).delete()

    _refused_both_ways(scene, match.public_code, raw)
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_match_after_the_organizer_is_unverified_is_404(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token()
    verifier = scene.organizer.verified_by
    assert verifier is not None
    unverify_organizer(scene.organizer, actor=verifier)

    _refused_both_ways(scene, match.public_code, raw)
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_self_reported_match_is_404(scene: Scene) -> None:
    from apps.matches.models import MatchFormat
    from apps.matches.services import record_match

    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=scene.players[:1],
        team_b=scene.players[2:3],
        games=((11, 4),),
        played_on=PLAYED_ON,
        submitted_by_user=scene.players[0].account,
    ).match

    _refused_both_ways(scene, match.public_code, scene.token())


@pytest.mark.parametrize("code", ["M-0000-0000-0000", "not-a-code"])
def test_unknown_and_malformed_codes_are_the_same_404(scene: Scene, code: str) -> None:
    _refused_both_ways(scene, code, scene.token())


def test_a_refused_application_is_404_before_any_player_is_read(
    scene: Scene,
) -> None:
    match = _submit(scene)
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=scene.organizer, application=other
    )

    response = _patch(
        match.public_code,
        _correction(scene, team_b=[{"code": "not-a-code"}]),
        _token(other, "matches:write"),
    )

    assert response.status_code == 404


# Auth and scope


@pytest.mark.parametrize("token", [_unapproved, _suspended, _revoked])
def test_an_unusable_token_gets_401(scene: Scene, token: Any) -> None:
    match = _submit(scene)
    raw = token(scene)
    assert raw is not None

    for response in (
        _patch(match.public_code, _correction(scene), raw),
        _delete(match.public_code, raw),
    ):
        assert response.status_code == 401
        assert response.json()["code"] == "unauthorized"
        assert "WWW-Authenticate" in response.headers
    assert _status(match) == MatchStatus.CONFIRMED


def test_no_token_gets_401(scene: Scene) -> None:
    match = _submit(scene)

    response = Client().delete(_url(match.public_code))

    assert response.status_code == 401


def test_a_read_token_gets_403_insufficient_scope(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token(Scope.MATCHES_READ)

    for response in (
        _patch(match.public_code, _correction(scene), raw),
        _delete(match.public_code, raw),
    ):
        assert response.status_code == 403
        assert response.json()["code"] == "insufficient_scope"
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_read_only_scope_set_gets_403_insufficient_scope(scene: Scene) -> None:
    match = _submit(scene)
    raw = scene.token()
    scene.application.scope_set = ScopeSet.READ_ONLY
    scene.application.save(update_fields=["scope_set"])

    response = _delete(match.public_code, raw)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert _status(match) == MatchStatus.CONFIRMED
