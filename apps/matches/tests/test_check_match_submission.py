"""``check_match_submission``: ``record_match``'s checks before any lock or
write, as one public function (#72, for the dry run #296). Made-up data
only.

It runs the same checks in the same order as ``record_match``: each
submitter's permission, then the batch, then inactive players, then the
Event's dates, ``validate_match``, and the model rules. It writes
nothing and takes no lock.
"""

from datetime import date
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, SubmissionBatch
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import (
    BATCH_REFUSED,
    MatchDraft,
    MatchValidationError,
    check_match_submission,
    record_match,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


@pytest.fixture
def event(application: PartnerApplication) -> Event:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    made: Event = EventFactory.create(organizer=organizer)
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _arguments(
    application: PartnerApplication, event: Event, players: list[Player], **extra: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "team_a": players[:1],
        "team_b": players[1:2],
        "games": [(11, 7)],
        "played_on": PLAYED_ON,
        "submitted_by_application": application,
        "external_id": "made-up-check",
        "event": event,
    }
    values.update(extra)
    return values


def _raised(call: Any, arguments: dict[str, Any]) -> Exception:
    try:
        call(**arguments)
    except (MatchPermissionDenied, MatchValidationError, ValueError) as error:
        return error
    raise AssertionError("nothing was raised")


def test_a_valid_submission_gives_a_draft_and_writes_nothing(
    application: PartnerApplication, event: Event, players: list[Player]
) -> None:
    with CaptureQueriesContext(connection) as queries:
        draft = check_match_submission(**_arguments(application, event, players))

    assert isinstance(draft, MatchDraft)
    assert draft.match.pk is None
    assert draft.match.external_id == "made-up-check"
    assert not Match.objects.exists()
    sql = " ".join(query["sql"].upper() for query in queries.captured_queries)
    assert "INSERT" not in sql
    assert "UPDATE" not in sql
    assert "ADVISORY" not in sql
    assert "FOR UPDATE" not in sql
    assert "FOR SHARE" not in sql
    assert "FOR KEY SHARE" not in sql


def _refused(
    application: PartnerApplication, event: Event, players: list[Player]
) -> dict[str, Any]:
    # A refused submitter with invalid scores and a misfit batch: the
    # permission check comes first.
    other = approved_application()
    batch = SubmissionBatch.objects.create(submitted_by_application=other)
    return _arguments(other, event, players, games=[(11, 10)], submission_batch=batch)


def _misfit_batch(
    application: PartnerApplication, event: Event, players: list[Player]
) -> dict[str, Any]:
    other = approved_application()
    batch = SubmissionBatch.objects.create(submitted_by_application=other)
    return _arguments(
        application, event, players, games=[(11, 10)], submission_batch=batch
    )


def _inactive_player(
    application: PartnerApplication, event: Event, players: list[Player]
) -> dict[str, Any]:
    account = players[1].account
    assert account is not None
    account.is_active = False
    account.save(update_fields=["is_active"])
    return _arguments(application, event, players, games=[(11, 10)])


def _bad_scores(
    application: PartnerApplication, event: Event, players: list[Player]
) -> dict[str, Any]:
    return _arguments(application, event, players, games=[(11, 10), (15, 2)])


def _outside_event_dates(
    application: PartnerApplication, event: Event, players: list[Player]
) -> dict[str, Any]:
    late = EventFactory.create(
        organizer=event.organizer,
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 2),
    )
    return _arguments(application, late, players)


@pytest.mark.parametrize(
    "case",
    [_refused, _misfit_batch, _inactive_player, _bad_scores, _outside_event_dates],
)
def test_it_raises_what_record_match_raises(
    application: PartnerApplication, event: Event, players: list[Player], case: Any
) -> None:
    arguments = case(application, event, players)

    checked = _raised(check_match_submission, arguments)
    recorded = _raised(record_match, arguments)

    assert type(checked) is type(recorded)
    assert str(checked) == str(recorded)
    if isinstance(checked, MatchValidationError):
        assert isinstance(recorded, MatchValidationError)
        assert checked.issues == recorded.issues
    assert not Match.objects.exists()


def test_the_permission_check_comes_first(
    application: PartnerApplication, event: Event, players: list[Player]
) -> None:
    error = _raised(check_match_submission, _refused(application, event, players))

    assert isinstance(error, MatchPermissionDenied)


def test_the_batch_check_comes_before_validation(
    application: PartnerApplication, event: Event, players: list[Player]
) -> None:
    error = _raised(check_match_submission, _misfit_batch(application, event, players))

    assert isinstance(error, ValueError)
    assert str(error) == BATCH_REFUSED


def test_inactive_players_come_before_validation(
    application: PartnerApplication, event: Event, players: list[Player]
) -> None:
    error = _raised(
        check_match_submission, _inactive_player(application, event, players)
    )

    assert isinstance(error, MatchValidationError)
    assert [issue.code for issue in error.issues] == ["unknown_player"]
