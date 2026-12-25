"""A moderator's bulk release never confirms what an app sent past its
trial for its players to decide (#558, ADR 0034, ADR 0128).

A repeat of an unsettled result and a correction are trial matches too,
but moderators settle no disputes: these wait for the players only. The
run counts them as refused, by application and by batch. A match recorded
in the trial is still released. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, end_direct_trial_for_test
from apps.matches.workflow import (
    BulkReleaseResult,
    confirm_match,
    dispute_match,
    edit_match,
    release_application_matches,
    release_submission_batch,
    void_match,
)
from apps.partners.models import PartnerApplication
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."
OTHER_GAMES = ((11, 1), (11, 2))
REFUSED = BulkReleaseResult(released=0, skipped=0, refused=1)


def _content(players: list[Player], **values: Any) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        **values,
    }


def _send(
    application: PartnerApplication, players: list[Player], **values: Any
) -> Match:
    return record_match(
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        **_content(players, **values),
    ).match


def _disputed(application: PartnerApplication, players: list[Player]) -> Match:
    return dispute_match(_send(application, players), actor=players[2].account)


def _release(application: PartnerApplication, moderator: User) -> BulkReleaseResult:
    return release_application_matches(
        application,
        recorded_since=(timezone.now() - timedelta(days=1)).date(),
        actor=moderator,
        reason=REASON,
    )


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application(trial=False)


def test_a_correction_of_a_disputed_match_is_not_released(
    app: PartnerApplication, players: list[Player], moderator: User
) -> None:
    corrected = edit_match(
        _disputed(app, players), actor=app, reason=REASON, **_content(players)
    )

    result = _release(app, moderator)

    assert (result.released, result.refused) == (0, 1)
    assert _status(corrected) == MatchStatus.PENDING
    for player in (players[0], players[2]):
        confirm_match(corrected, actor=player.account)
    assert _status(corrected) == MatchStatus.CONFIRMED


def test_a_resend_of_a_disputed_match_is_not_released(
    app: PartnerApplication, players: list[Player], moderator: User
) -> None:
    void_match(_disputed(app, players), actor=app, reason=REASON)
    again = _send(app, players)

    result = _release(app, moderator)

    assert (result.released, result.refused) == (0, 1)
    assert _status(again) == MatchStatus.PENDING


def test_a_batch_release_leaves_a_resend_to_its_players(
    app: PartnerApplication, players: list[Player], moderator: User
) -> None:
    _disputed(app, players)
    batch = SubmissionBatch.objects.create(submitted_by_application=app)
    again = _send(app, players, games=OTHER_GAMES, submission_batch=batch)

    result = release_submission_batch(batch, actor=moderator, reason=REASON)

    assert result == REFUSED
    assert _status(again) == MatchStatus.PENDING


def test_a_correction_of_a_trial_match_is_not_released(
    players: list[Player], moderator: User
) -> None:
    app = direct_application()
    match = _send(app, players)
    end_direct_trial_for_test(app)
    corrected = edit_match(match, actor=app, **_content(players, games=OTHER_GAMES))

    result = _release(app, moderator)

    assert (result.released, result.refused) == (0, 1)
    assert _status(corrected) == MatchStatus.PENDING


def test_a_match_recorded_in_the_trial_is_still_released(
    players: list[Player], moderator: User
) -> None:
    app = direct_application()
    match = _send(app, players)
    end_direct_trial_for_test(app)

    result = _release(app, moderator)

    assert result == BulkReleaseResult(released=1, skipped=0, refused=0)
    assert _status(match) == MatchStatus.CONFIRMED
