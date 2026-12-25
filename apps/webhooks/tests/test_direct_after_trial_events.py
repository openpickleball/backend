"""Events around what an application may settle after its trial (#558, ADR
0128, ADR 0135).

Out of its trial an application confirms a player's self-report, voids or
corrects its own disputed direct match, and vouches for one on hold. Its
events never go past what it can read through the API, and never hint at a
dispute it has no part in. Each test runs the real services. Made-up data
only.
"""

from typing import Any

import pytest
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.permissions import partner_readable
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, end_direct_trial_for_test
from apps.matches.workflow import (
    confirm_match,
    dispute_match,
    edit_match,
    resolve_dispute,
    settle_restated,
    void_match,
    vouch_for_match,
    withdraw_dispute,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.services import ReplayOutcome, replay_ratings
from apps.webhooks.models import WebhookEvent
from apps.webhooks.tests.builders import endpoint_for, link_player

pytestmark = pytest.mark.django_db

EXTERNAL_ID = "made-up-match-1"
REASON = "Made-up reason marker."
OTHER_GAMES = ((11, 1), (11, 2))

type Sent = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def trusted() -> PartnerApplication:
    """An application out of its trial that wants every event."""
    application = direct_application(trial=False)
    endpoint_for(application)
    return application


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
    """A submission by ``application``, with no Event unless one is given."""
    if "event" not in values:
        values["match_type"] = MatchType.LEAGUE
    values.setdefault("external_id", EXTERNAL_ID)
    return record_match(
        submitted_by_application=application, **_content(players, **values)
    ).match


def _report(players: list[Player], **values: Any) -> Match:
    """A player's own report, confirmed by the first team only."""
    match = record_match(
        submitted_by_user=players[0].account, **_content(players, **values)
    ).match
    return confirm_match(match, actor=players[0].account)


def _confirm(match: Match, players: list[Player]) -> None:
    """One player of each team confirms ``match``."""
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)


def _sent(application: PartnerApplication) -> Sent:
    """The application's events so far, as (type, data), and forget them."""
    found = WebhookEvent.objects.filter(endpoint__application=application)
    events = [
        (event.event_type, event.payload["data"]) for event in found.order_by("pk")
    ]
    found.delete()
    return events


def _event(event_type: str, match: Match, status: str, **more: Any) -> Any:
    return (
        event_type,
        {
            "match": match.public_code,
            "external_id": match.external_id,
            "status": status,
            **more,
        },
    )


def _updated(match: Match, correction: Match, status: str) -> Any:
    return _event(
        "match.updated",
        match,
        "voided",
        correction=correction.public_code,
        correction_status=status,
    )


# A player's report the application confirmed is never its match. Only a
# match with no external ID confirms one since #712.


def _withdrawn_dispute(match: Match, players: list[Player]) -> None:
    dispute_match(match, actor=players[3].account)
    withdraw_dispute(match, actor=players[3].account)


def _corrected_by_a_player(match: Match, players: list[Player]) -> None:
    dispute_match(match, actor=players[3].account)
    correction = edit_match(
        match,
        actor=players[3].account,
        as_player=True,
        **_content(players, games=OTHER_GAMES),
    )
    confirm_match(correction, actor=players[0].account)


@pytest.mark.parametrize("change", [_withdrawn_dispute, _corrected_by_a_player])
@pytest.mark.parametrize("with_event", [False, True], ids=["direct", "event"])
def test_a_report_the_application_confirmed_gives_it_no_event(
    with_event: bool,
    change: Any,
    trusted: PartnerApplication,
    players: list[Player],
) -> None:
    values: dict[str, Any] = {}
    if with_event:
        organizer = verified_organizer()
        OrganizerApplicationGrantFactory.create(
            organizer=organizer, application=trusted
        )
        values["event"] = EventFactory.create(organizer=organizer)
    # It is linked to every player, and still gets no match event.
    for player in players:
        link_player(trusted, player)
    report = _report(players)

    confirmed = _send(trusted, players, external_id="", **values)

    assert confirmed == report
    assert confirmed.status == MatchStatus.CONFIRMED
    assert not Match.objects.filter(partner_readable(trusted)).exists()
    assert _sent(trusted) == []

    change(report, players)

    assert Match.objects.filter(status=MatchStatus.CONFIRMED).count() == 1
    assert not Match.objects.filter(partner_readable(trusted)).exists()
    assert _sent(trusted) == []


# The application ends the dispute on its own match.


@pytest.mark.parametrize("through", [void_match, resolve_dispute])
def test_its_void_of_its_disputed_match_is_one_event(
    through: Any, trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)
    _sent(trusted)
    dispute_match(match, actor=players[3].account)
    assert _sent(trusted) == []

    options = {} if through is void_match else {"outcome": MatchStatus.VOIDED}
    through(match, actor=trusted, reason=REASON, **options)

    assert _sent(trusted) == [_event("match.deleted", match, "voided")]


@pytest.mark.parametrize("games", [WORKFLOW_GAMES, OTHER_GAMES], ids=["same", "other"])
def test_its_correction_of_its_disputed_match_waits_for_the_players(
    games: Any, trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _send(trusted, players)
    dispute_match(match, actor=players[3].account)
    _sent(trusted)

    correction = edit_match(
        match, actor=trusted, reason=REASON, **_content(players, games=games)
    )

    assert _sent(trusted) == [_updated(match, correction, "pending")]
    confirm_match(correction, actor=players[0].account)
    assert _sent(trusted) == []
    confirm_match(correction, actor=players[2].account)
    assert _sent(trusted) == [_event("match.confirmed", correction, "confirmed")]


# A repeat of a result that rests on its players.


def test_a_repeat_is_confirmed_by_its_players_only(players: list[Player]) -> None:
    application = direct_application()
    endpoint_for(application)
    first = _send(application, players)
    end_direct_trial_for_test(application)
    void_match(first, actor=application)
    assert _sent(application) == [_event("match.deleted", first, "voided")]

    again = _send(application, players, external_id="made-up-match-2")

    assert again.status == MatchStatus.PENDING
    assert _sent(application) == []
    _confirm(again, players)
    assert _sent(application) == [_event("match.confirmed", again, "confirmed")]


def test_a_correction_into_a_repeat_is_confirmed_by_its_players_only(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    disputed = _send(trusted, players)
    dispute_match(disputed, actor=players[3].account)
    void_match(disputed, actor=trusted, reason=REASON)
    others = [*players[:3], PlayerFactory.create()]
    match = _send(trusted, others, external_id="made-up-match-2")
    assert match.status == MatchStatus.CONFIRMED
    _sent(trusted)

    correction = edit_match(match, actor=trusted, **_content(players))

    assert _sent(trusted) == [_updated(match, correction, "pending")]
    _confirm(correction, players)
    assert _sent(trusted) == [_event("match.confirmed", correction, "confirmed")]


# A dispute the application has no part in.


@pytest.mark.parametrize("disputed", [False, True])
def test_a_dispute_on_a_report_it_never_touched_changes_no_event(
    disputed: bool, trusted: PartnerApplication, players: list[Player]
) -> None:
    for player in players:
        link_player(trusted, player)
    report = _report(players, games=OTHER_GAMES)
    if disputed:
        dispute_match(report, actor=players[3].account)
    assert _sent(trusted) == []

    match = _send(trusted, players)

    # The same one event, whether or not the report is disputed.
    assert _sent(trusted) == [_event("match.confirmed", match, "confirmed")]


@pytest.mark.parametrize("disputed", [False, True])
def test_the_same_scores_as_a_report_change_no_event(
    disputed: bool, trusted: PartnerApplication, players: list[Player]
) -> None:
    """Its own match is recorded beside a pending report (#712), and a
    disputed one refuses it."""
    report = _report(players)
    if disputed:
        dispute_match(report, actor=players[3].account)
        with pytest.raises(DuplicateMatchError):
            _send(trusted, players)
        assert _sent(trusted) == []
        return

    match = _send(trusted, players)

    assert _sent(trusted) == [_event("match.confirmed", match, "confirmed")]
    confirm_match(report, actor=players[2].account)
    dispute_match(report, actor=players[3].account)
    assert _sent(trusted) == []


def test_a_hold_that_two_senders_end_sends_no_event(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    """A match that counts again was confirmed before (ADR 0135)."""
    other = direct_application(trial=False)
    _send(other, players)
    _send(trusted, players, games=OTHER_GAMES)
    assert Match.objects.counted().count() == 0
    _sent(trusted)

    with pytest.raises(DuplicateMatchError) as refused:
        _send(trusted, players, external_id="made-up-match-2")
    settle_restated(refused.value)

    assert Match.objects.counted().count() == 2
    assert _sent(trusted) == []


def _replay() -> None:
    assert replay_ratings() == ReplayOutcome.REPLAYED


def _rating_data(sent: Sent) -> list[dict[str, Any]]:
    """The data of ``sent``, which holds rating events only."""
    assert [event_type for event_type, _ in sent] == ["rating.updated"] * len(sent)
    return [data for _, data in sent]


@pytest.mark.parametrize("touched", [True, False], ids=["confirmed_it", "never"])
def test_a_rating_that_follows_a_dispute_names_no_match(
    touched: bool,
    trusted: PartnerApplication,
    players: list[Player],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    """A player disputes a report, which the application confirmed or never
    touched, and the replay takes the rating away. The event reads like
    any other replay's."""
    link_player(trusted, players[0])
    with django_capture_on_commit_callbacks(execute=True):
        report = _report(players)
        if touched:
            _send(trusted, players, external_id="")
        # It is rated only once a player on each team confirmed it.
        confirm_match(report, actor=players[2].account)
    [rated] = _rating_data(_sent(trusted))
    assert rated["rating"] is not None
    assert rated["match"] is None

    dispute_match(report, actor=players[3].account)
    assert _sent(trusted) == []
    _replay()

    [removed] = _rating_data(_sent(trusted))
    assert removed["old_rating"] == rated["rating"]
    assert removed["rating"] is None
    assert removed["match"] is None
    assert set(removed) == set(rated)
    assert report.public_code not in str((rated, removed))


# A hold and its release.


@pytest.mark.parametrize("by_application", [True, False], ids=["app", "players"])
def test_a_release_is_no_match_event(
    by_application: bool,
    trusted: PartnerApplication,
    players: list[Player],
) -> None:
    link_player(trusted, players[0])
    report = _report(players, games=OTHER_GAMES)
    confirm_match(report, actor=players[2].account)
    _sent(trusted)

    match = _send(trusted, players)

    # It is on hold, and the event is that of any confirmed match.
    assert not match.is_counted()
    assert _sent(trusted) == [_event("match.confirmed", match, "confirmed")]
    _replay()
    _sent(trusted)

    if by_application:
        vouch_for_match(match, actor=trusted)
    else:
        vouch_for_match(match, actor=players[0].account)
        vouch_for_match(match, actor=players[2].account)
    vouch_for_match(report, actor=players[0].account)
    vouch_for_match(report, actor=players[2].account)

    assert Match.objects.get(pk=match.pk).is_counted()
    assert _sent(trusted) == []
    _replay()
    [rated] = _rating_data(_sent(trusted))
    assert rated["player"] == players[0].public_code
    assert rated["rating"] is not None
    assert rated["match"] is None


def test_no_one_elses_vouch_or_hold_is_an_event(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    other = direct_application(trial=False)
    endpoint_for(other)
    link_player(other, players[0])
    _confirm(_report(players, games=OTHER_GAMES), players)

    match = _send(trusted, players)
    vouch_for_match(match, actor=trusted)

    assert _sent(other) == []
