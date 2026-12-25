"""The emails about a void no member can settle promise nothing (#761).

A trial Organizer may void a results file's pending matches. Their
players may dispute such a void, but no member ever settles it
(``settles_void_dispute``), nor while the Organizer is unverified or in
its trial. So the void notice, the void dispute notice, and the digest
must not say that the organizer reviews the dispute or can restore the
match. The wording for a void a member can settle does not change.
Made-up data only.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from django.core.mail import EmailMultiAlternatives

from apps.accounts.models import User
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import end_trial_for_test, verified_organizer
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.emails import (
    DigestLine,
    render_notice_digest,
    render_void_dispute_notice,
    render_void_notice,
)
from apps.matches.models import Match, Team
from apps.matches.permissions import settles_void_dispute
from apps.matches.tests.void_dispute_builders import (
    REASON,
    back_to_trial,
    event_match,
    member_of,
    organizer_void,
    unverify,
)
from apps.matches.workflow import dispute_void, void_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REVIEWS = "The organizer then reviews it."
CAN_SETTLE = "can keep the void, restore the match, or correct it"
COMES_BACK = "If the match comes back, OPEN tells you."
CANNOT = "The organizer cannot bring this match back"
ENDS_ON = datetime.now(UTC).date() + timedelta(days=30)


def _trial_void(players: list[Player], *, trial_ended: bool = False) -> Match:
    event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    member = member_of(event)
    match = event_match(event, players, member)
    void_match(match, actor=member, reason=REASON, as_organizer=True, upload=True)
    if trial_ended:
        end_trial_for_test(event.organizer)
    return Match.objects.get(pk=match.pk)


def _normal_void(
    players: list[Player], after: Callable[[Organizer], None] | None = None
) -> Match:
    event: Event = EventFactory.create(organizer=verified_organizer())
    member = member_of(event)
    match = organizer_void(event_match(event, players, member), member)
    if after is not None:
        after(event.organizer)
    return Match.objects.get(pk=match.pk)


# Each way a dispute of a void has nobody to settle it.
UNSETTLEABLE: dict[str, Callable[[list[Player]], Match]] = {
    "a trial match": _trial_void,
    "a trial match after the trial": lambda p: _trial_void(p, trial_ended=True),
    "an organizer back in its trial": lambda p: _normal_void(p, back_to_trial),
    "an unverified organizer": lambda p: _normal_void(p, unverify),
}
every_cause = pytest.mark.parametrize("cause", UNSETTLEABLE)


def _bodies(message: EmailMultiAlternatives) -> list[str]:
    """The text body and the HTML body, both read by players."""
    assert_clean_message(message)
    [alternative] = message.alternatives
    return [str(message.body), str(alternative[0])]


def _digest(account: User, kind: str, matches: list[Match]) -> list[str]:
    ends_on = ENDS_ON if kind == "match_void_disputed" else None
    lines = [DigestLine(match, Team.A, ends_on) for match in matches]
    return _bodies(render_notice_digest(account, {kind: lines}))


@every_cause
def test_the_void_notice_promises_no_review(players: list[Player], cause: str) -> None:
    match = UNSETTLEABLE[cause](players)

    for body in _bodies(render_void_notice(players[0].account, match, team=Team.A)):
        assert "you can dispute the void" in body
        assert REVIEWS not in body
        assert CANNOT in body


@every_cause
def test_the_void_dispute_notice_promises_no_return(
    players: list[Player], cause: str
) -> None:
    match = UNSETTLEABLE[cause](players)
    dispute_void(match, actor=players[0].account)

    message = render_void_dispute_notice(
        players[2].account, match, team=Team.B, ends_on=ENDS_ON
    )

    for body in _bodies(message):
        assert CAN_SETTLE not in body
        assert COMES_BACK not in body
        assert CANNOT in body
        assert "the match stays voided" in body


@every_cause
def test_a_digest_of_only_such_disputes_promises_no_return(
    players: list[Player], cause: str
) -> None:
    match = UNSETTLEABLE[cause](players)
    dispute_void(match, actor=players[0].account)

    for body in _digest(players[1].account, "match_void_disputed", [match]):
        assert CAN_SETTLE not in body
        assert body.count(CANNOT) == 1


def test_a_digest_of_both_sorts_says_which_cannot_come_back(
    players: list[Player],
) -> None:
    normal, trial = _normal_void(players), _trial_void(players)
    for match in (normal, trial):
        dispute_void(match, actor=players[0].account)

    text, page = _digest(players[1].account, "match_void_disputed", [normal, trial])

    for body in (text, page):
        assert CAN_SETTLE in body
        assert body.count(CANNOT) == 1
    # In the text body a match's lines follow its code.
    of_normal, of_trial = text.split(f"Match {trial.public_code}")
    assert CANNOT not in of_normal
    assert CANNOT in of_trial


def test_the_wording_for_a_void_a_member_can_settle_is_unchanged(
    players: list[Player],
) -> None:
    match = _normal_void(players)
    account = players[1].account

    for body in _bodies(render_void_notice(account, match, team=Team.A)):
        assert f"(UTC). {REVIEWS} If you think the organizer is at fault" in body
        assert CANNOT not in body

    dispute_void(match, actor=players[0].account)
    notice = render_void_dispute_notice(account, match, team=Team.A, ends_on=ENDS_ON)
    for body in _bodies(notice):
        assert f"The event's organizer {CAN_SETTLE}. {COMES_BACK}" in body
        assert CANNOT not in body
    for body in _digest(account, "match_void_disputed", [match]):
        assert (
            f"while the dispute is open. The organizer {CAN_SETTLE} from its page. "
            "If nobody settles a dispute first" in body
        )
        assert CANNOT not in body


@every_cause
def test_no_member_settles_these_disputes(players: list[Player], cause: str) -> None:
    """The fact the wording rests on."""
    match = UNSETTLEABLE[cause](players)
    assert match.event is not None
    dispute_void(match, actor=players[0].account)

    assert not settles_void_dispute(member_of(match.event), match)
