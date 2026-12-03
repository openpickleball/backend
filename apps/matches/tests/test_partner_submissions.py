"""The shared partner per-match checks (#72, for the dry run #296):
``check_partner_submission`` and ``submit_partner_submission`` in
``apps.matches.partner_submissions``. Made-up data only."""

from typing import Any

import pytest

from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, SubmissionBatch
from apps.matches.partner_submissions import (
    check_partner_submission,
    submit_partner_submission,
)
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import MatchIssue, MatchValidationError
from apps.matches.submission_format import (
    UNKNOWN_EVENT_MESSAGE,
    MatchSubmissionIn,
    PlatformPlayerResolver,
    no_platform_mapping,
)
from apps.matches.tests.test_partner_api import Scene, _scene

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _unused() -> PlatformPlayerResolver:
    raise AssertionError("the resolver was asked for before the authority check")


def _submission(scene: Scene, **overrides: Any) -> MatchSubmissionIn:
    return MatchSubmissionIn.model_validate(scene.payload(**overrides))


def test_an_unknown_event_is_located_under_the_prefix(scene: Scene) -> None:
    submission = _submission(scene, event="E-0000-0000")

    with pytest.raises(MatchValidationError) as caught:
        check_partner_submission(
            scene.application, submission, resolver=_unused, prefix="body.matches.4"
        )

    assert list(caught.value.issues) == [
        MatchIssue("body.matches.4.event", "unknown_event", UNKNOWN_EVENT_MESSAGE)
    ]


def test_a_refused_event_is_forbidden_before_the_resolver(scene: Scene) -> None:
    event = EventFactory.create(organizer=verified_organizer())
    submission = _submission(
        scene,
        event=event.public_code,
        team_b=[{"platform_player_id": "made-up-unknown"}],
    )

    with pytest.raises(MatchPermissionDenied):
        check_partner_submission(
            scene.application, submission, resolver=_unused, prefix="body"
        )


def test_a_permitted_submission_resolves(scene: Scene) -> None:
    resolved = check_partner_submission(
        scene.application,
        _submission(scene),
        resolver=lambda: no_platform_mapping,
        prefix="body",
    )

    assert resolved.event == scene.event
    assert resolved.team_a == (scene.players[0],)


def test_submit_records_in_the_batch_and_locates_errors(scene: Scene) -> None:
    batch = SubmissionBatch.objects.create(submitted_by_application=scene.application)
    submitted = submit_partner_submission(
        scene.application,
        _submission(scene),
        resolver=lambda: no_platform_mapping,
        prefix="body",
        submission_batch=batch,
    )

    assert submitted.recorded.created
    assert submitted.recorded.match.submission_batch_id == batch.pk
    assert submitted.resolved.event == scene.event

    with pytest.raises(MatchValidationError) as caught:
        submit_partner_submission(
            scene.application,
            _submission(scene, games=[{"team_a": 11, "team_b": 10}]),
            resolver=lambda: no_platform_mapping,
            prefix="body.matches.2",
        )
    assert caught.value.issues
    assert all(
        issue.field.startswith("body.matches.2.") for issue in caught.value.issues
    )
    assert Match.objects.count() == 1
