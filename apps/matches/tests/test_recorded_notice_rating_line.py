"""The recorded notice tells players when OPEN rates a report (#558).

An organizer's or an app's exact duplicate confirms a player's report, but
the match stays ``self_reported``, so the engine rates it only once a
player on each team confirms it (ADR 0024). The notice says so for such a
match, and claims "without your confirmation" only for matches that are
not a player's report.
Made-up data only.
"""

from typing import Any

import pytest
from django.core import mail
from django.test import Client

from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import notices
from apps.matches.emails import render_recorded_notice
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match, dispute_match
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import to_engine_match

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

RATES = "OPEN rates this match once a player on each team confirms it."
ASKS = "If the score is right, confirm it from its page."
BOTH = "Both teams confirmed this match."
WITHOUT = "without your confirmation"
OTHERS = (
    "Unless a match below says otherwise, it counts toward ratings "
    "without your confirmation."
)


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application(trial=False)


@pytest.fixture
def players() -> list[Player]:
    """The reporter, then the player on the other team."""
    return [PlayerFactory.create(), PlayerFactory.create()]


def _record(players: list[Player], score: int = 7, **kwargs: Any) -> Match:
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, score),),
        played_on=WORKFLOW_PLAYED_ON,
        **kwargs,
    ).match
    match.refresh_from_db()
    return match


def _direct(app: PartnerApplication, players: list[Player], score: int = 7) -> Match:
    return _record(
        players, score, submitted_by_application=app, match_type=MatchType.LEAGUE
    )


def _report(players: list[Player], score: int = 7) -> Match:
    """The first player's pending report, as the API records it."""
    match = _record(players, score, submitted_by_user=players[0].account)
    return confirm_match(match, actor=players[0].account)


def _for_event(app: PartnerApplication, players: list[Player], score: int = 7) -> Match:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=app)
    event = EventFactory.create(organizer=organizer)
    return _record(players, score, submitted_by_application=app, event=event)


CONFIRMS: dict[str, Any] = {"direct": _direct, "event": _for_event}


def _texts(player: Player) -> list[str]:
    """The text and HTML bodies of the player's one email."""
    [message] = [m for m in mail.outbox if m.to == [player.account.email]]
    [(html, _)] = getattr(message, "alternatives", [])
    return [str(message.body), str(html)]


def _send(*matches: Match, other: Match | None = None) -> None:
    """Send the recorded notices, in a digest when ``other`` is disputed."""
    for match in matches:
        notices.send_recorded_notice(match.pk)
    if other is not None:
        notices.send_dispute_notices(other.pk, "A")
        notices.send_dispute_notices(other.pk, "B")
    run_digests()


@pytest.mark.parametrize("confirms", CONFIRMS)
def test_a_confirmed_report_says_when_it_is_rated(
    confirms: str, app: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    assert CONFIRMS[confirms](app, players) == report
    report.refresh_from_db()
    assert report.status == MatchStatus.CONFIRMED

    _send(report)

    for text in _texts(players[1]):
        assert f"{RATES} {ASKS}" in text
        assert WITHOUT not in text
    # The reporter's team confirmed it already.
    for text in _texts(players[0]):
        assert RATES in text
        assert ASKS not in text
        assert WITHOUT not in text


@pytest.mark.parametrize("confirms", CONFIRMS)
def test_the_digest_says_it_too(
    confirms: str, app: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    CONFIRMS[confirms](app, players)
    disputed = _direct(app, players, 3)
    dispute_match(disputed, actor=players[0].account)

    _send(report, other=disputed)

    for text in _texts(players[1]):
        assert "Updates on your matches" in text or "There are updates" in text
        assert text.count(f"{RATES} {ASKS}") == 1
        assert str(disputed.public_code) in text
        assert WITHOUT not in text


@pytest.mark.parametrize("in_digest", [False, True], ids=["recorded", "digest"])
@pytest.mark.parametrize("ordinary", CONFIRMS)
def test_a_mixed_list_speaks_for_each_match(
    ordinary: str, in_digest: bool, app: PartnerApplication, players: list[Player]
) -> None:
    """The ordinary match still says it counts without a confirmation."""
    report = _report(players)
    _direct(app, players)
    counts = CONFIRMS[ordinary](app, players, 5)
    assert counts != report
    disputed = None
    if in_digest:
        disputed = _direct(app, players, 3)
        dispute_match(disputed, actor=players[0].account)

    _send(report, counts, other=disputed)

    for text in _texts(players[1]):
        assert OTHERS in text
        assert text.count(WITHOUT) == 1
        assert text.count(RATES) == 1
        # The line is inside the report's own entry or card.
        entry = text[text.index(f"Match {report.public_code}") :]
        assert RATES in entry[: entry.index("http")]


@pytest.mark.parametrize("confirms", CONFIRMS)
def test_a_report_both_teams_confirmed_has_no_line_and_no_claim(
    confirms: str, app: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)
    CONFIRMS[confirms](app, players)
    confirm_match(report, actor=players[1].account)

    _send(report)

    for player in players:
        for text in _texts(player):
            assert RATES not in text
            assert BOTH not in text
            assert WITHOUT not in text


@pytest.mark.parametrize("in_digest", [False, True], ids=["recorded", "digest"])
def test_in_a_mixed_list_it_says_both_teams_confirmed(
    in_digest: bool, app: PartnerApplication, players: list[Player]
) -> None:
    """So "unless a match below says otherwise" stays true."""
    report = _report(players)
    _direct(app, players)
    confirm_match(report, actor=players[1].account)
    counts = _direct(app, players, 5)
    disputed = None
    if in_digest:
        disputed = _direct(app, players, 3)
        dispute_match(disputed, actor=players[0].account)

    _send(report, counts, other=disputed)

    for text in _texts(players[1]):
        assert OTHERS in text
        assert text.count(WITHOUT) == 1
        assert RATES not in text
        assert text.count(BOTH) == 1
        entry = text[text.index(f"Match {report.public_code}") :]
        assert BOTH in entry[: entry.index("http")]


def test_a_list_of_reports_only_claims_nothing(
    app: PartnerApplication, players: list[Player]
) -> None:
    """One both teams confirmed, and one that waits."""
    done, waiting = _report(players), _report(players, 4)
    _direct(app, players)
    _direct(app, players, 4)
    confirm_match(done, actor=players[1].account)

    _send(done, waiting)

    for text in _texts(players[1]):
        assert WITHOUT not in text
        assert BOTH not in text
        assert text.count(RATES) == 1


@pytest.mark.parametrize("confirms", CONFIRMS)
def test_an_ordinary_match_has_no_line(
    confirms: str, app: PartnerApplication, players: list[Player]
) -> None:
    match = CONFIRMS[confirms](app, players)
    assert match.match_type != MatchType.SELF_REPORTED

    _send(match)

    sentence = {
        "direct": "A match you played in was recorded on OPEN. It counts toward "
        "ratings without your confirmation. Scores show your team first.",
        "event": "An event organizer recorded a match you played in on OPEN. A "
        "match an organizer records counts toward ratings without your "
        "confirmation. Scores show your team first.",
    }[confirms]
    for text in _texts(players[1]):
        assert sentence in text
        assert RATES not in text


def test_a_disputed_report_is_not_asked_to_be_confirmed(
    app: PartnerApplication, players: list[Player]
) -> None:
    """Confirming a disputed match is refused, so the email does not ask."""
    report = _report(players)
    _direct(app, players)
    dispute_match(report, actor=players[0].account)

    _send(report)

    for text in _texts(players[1]):
        assert RATES in text
        assert ASKS not in text


def test_a_teammates_confirmation_is_enough(app: PartnerApplication) -> None:
    four = [PlayerFactory.create() for _ in range(4)]
    values: dict[str, Any] = {
        "format": MatchFormat.DOUBLES,
        "team_a": four[:2],
        "team_b": four[2:],
        "games": ((11, 7),),
        "played_on": WORKFLOW_PLAYED_ON,
    }
    report = record_match(submitted_by_user=four[0].account, **values).match
    confirm_match(report, actor=four[0].account)
    record_match(submitted_by_application=app, match_type=MatchType.LEAGUE, **values)

    _send(report)

    for player, asked in zip(four, (False, False, True, True), strict=True):
        for text in _texts(player):
            assert RATES in text
            assert (ASKS in text) is asked


def test_the_other_team_can_do_what_the_email_asks(
    app: PartnerApplication, players: list[Player]
) -> None:
    """confirm_match accepts the confirmed report and records the row the
    engine needs."""
    report = _report(players)
    _direct(app, players)
    codes = {str(player.public_code) for player in players}
    assert to_engine_match(report).confirmed_by < codes
    client = Client()
    client.force_login(players[1].account)

    response = client.post(f"/api/v1/matches/{report.public_code}/confirm")

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "confirmed"
    assert response.json()["confirmed_by_team"] == {"a": True, "b": True}
    assert to_engine_match(Match.objects.get(pk=report.pk)).confirmed_by == codes


def test_the_confirmations_are_read_in_one_query(
    app: PartnerApplication, players: list[Player], django_assert_num_queries: Any
) -> None:
    from apps.matches.emails import _rating_waits

    reports = [_report(players, score) for score in (1, 2, 3)]
    ordinary = _direct(app, players, 8)

    with django_assert_num_queries(1):
        assert _rating_waits([*reports, ordinary]) == {
            report.pk: {"B"} for report in reports
        }
    with django_assert_num_queries(0):
        assert _rating_waits([ordinary]) == {}
    assert render_recorded_notice(players[1], [ordinary]).to == [
        players[1].account.email
    ]
