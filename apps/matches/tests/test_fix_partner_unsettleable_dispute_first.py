"""A disputed match the application cannot settle answers 409 before its
players are resolved (#33 review). Made-up data only.

While the Event's Organizer is in its trial, or for a trial match, the
players settle a dispute (ADR 0064). The partner PATCH answers such a
match with 409 whatever the body names, so an unknown or unmapped
player must not turn it into a 422.
"""

import pytest

from apps.audit.models import AuditEvent
from apps.matches.models import Match, MatchStatus
from apps.matches.tests.test_partner_api import _scene
from apps.matches.tests.test_partner_match_changes import (
    _correction,
    _disputed,
    _patch,
)

pytestmark = pytest.mark.django_db

REASON = "Made-up reason for a test."


@pytest.mark.parametrize(
    "team_a",
    [[{"code": "not-a-code"}], [{"platform_player_id": "made-up-unlinked"}]],
    ids=["unknown_code", "unmapped_platform_id"],
)
def test_an_unsettleable_dispute_is_409_before_players_resolve(
    team_a: list[dict[str, str]],
) -> None:
    trial = _scene(trial=True)
    match = _disputed(trial)
    counts = (Match.objects.count(), AuditEvent.objects.count())

    response = _patch(
        match.public_code,
        _correction(trial, team_a=team_a, reason=REASON),
        trial.token(),
    )

    assert response.status_code == 409, response.content
    assert response.json()["code"] == "match_status"
    assert Match.objects.get(pk=match.pk).status == MatchStatus.DISPUTED
    assert (Match.objects.count(), AuditEvent.objects.count()) == counts
