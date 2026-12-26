"""Sending Rating Notices (#58, ADR 0145).

``send_rating_notices()`` sends each player one email a UTC day at most,
with the rating before the first change and after the last, within the
digest share of the daily email budget. Everything is checked again at
send time. Made-up data only.
"""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings as django_settings
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.db import connection, models, transaction
from django.test import TestCase
from pytest_django.fixtures import Settings

from apps.accounts.deletion import deleted_email
from apps.accounts.models import User
from apps.emails import budget
from apps.emails.models import QueuedEmail
from apps.emails.services import queue_email
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.players.models import GenderDivision, Player
from apps.ratings import notices, schemas
from apps.ratings.display import two_decimals
from apps.ratings.models import RatingNotice, RatingState
from apps.ratings.services import LiveUpdateOutcome, update_ratings_for_match
from apps.ratings.tests.builders import PLAYED_ON, saved_match
from apps.ratings.tests.factories import (
    make_history,
    make_state,
    state_values,
)
from apps.ratings.tests.notices import replayed, run_notices, verified_player

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 10)
NEXT_DAY = date(2026, 12, 11)
WAIT_SECONDS = 20
PROVISIONAL = (
    "Provisional: this rating can still change when OPEN recalculates ratings "
    "and as you play more matches."
)


@pytest.fixture(autouse=True)
def _emails_on(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = True
    _set_day(monkeypatch, DAY)


def _set_day(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    monkeypatch.setattr(budget, "_today", lambda: day)
    monkeypatch.setattr(notices, "_today", lambda: day)


def _used() -> int:
    return int(cache.get(budget.counter_key(DAY)) or 0)


def _told(player: Player, rating: float = 3.421) -> None:
    """Give ``player`` a doubles rating they already know about."""
    replayed(player, rating, matches_played=1)
    RatingNotice.objects.filter(player=player).delete()


def _html(message: Any) -> str:
    [(html, mimetype)] = message.alternatives
    assert mimetype == "text/html"
    return str(html)


# One email, from before the first change to after the last.


def test_three_matches_in_one_day_send_one_email() -> None:
    sides = {
        Team.A: [verified_player(gender_division=GenderDivision.MENS)],
        Team.B: [verified_player(gender_division=GenderDivision.MENS)],
    }
    [player] = sides[Team.A]

    def play(day: int) -> None:
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players=sides,
            event=EventFactory.create(kind=EventKind.TOURNAMENT),
            played_on=PLAYED_ON + timedelta(days=day),
        )
        assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    play(0)
    run_notices()
    before = two_decimals(RatingState.objects.get(player=player).rating)
    mail.outbox.clear()
    RatingNotice.objects.update(sent_on=DAY - timedelta(days=1))

    for day in (1, 2, 3):
        play(day)
    result = run_notices()

    state = RatingState.objects.get(player=player)
    assert state.matches_played == 4
    assert (result.sent, result.dropped, result.failed) == (2, 0, 0)
    [message] = [m for m in mail.outbox if m.to == [player.account.email]]
    assert f"Singles\n{before} to {two_decimals(state.rating)}" in message.body


def test_the_email_says_everything_a_rating_must_carry() -> None:
    player = verified_player()
    _told(player)
    replayed(player, 3.514, matches_played=2, reliability=41.5, established=True)

    run_notices()

    [message] = mail.outbox
    code = player.public_code
    front = django_settings.FRONTEND_URL
    assert message.to == [player.account.email]
    assert message.subject == "Your OPEN demonstration rating changed"
    assert message.body == (
        "OPEN\n\n"
        "Your OPEN rating changed.\n\n"
        "Doubles\n"
        "3.42 to 3.51\n"
        "Reliability: Building\n\n"
        "This is a demonstration rating, not an official OPEN rating.\n\n"
        f"See your ratings: {front}/players/{code}\n\n"
        "You received this email because your OPEN rating changed. You can "
        f"turn off rating change emails in your settings: {front}/settings\n"
        "This is an automated message from OPEN, the Open Pickleball "
        "Evaluation Network."
    )
    html = _html(message)
    for text in (
        "Doubles",
        "3.42 to 3.51",
        "Reliability: Building",
        "This is a demonstration rating, not an official OPEN rating.",
        f'href="{front}/players/{code}"',
        f'href="{front}/settings"',
    ):
        assert text in html
    assert "Provisional" not in message.body + html
    assert_clean_message(message)


def test_a_rating_with_live_updates_is_called_provisional() -> None:
    match, players = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [verified_player()], Team.B: [verified_player()]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    update_ratings_for_match(match.pk)

    run_notices()

    assert len(mail.outbox) == len(players[Team.A] + players[Team.B])
    for message in mail.outbox:
        assert PROVISIONAL in message.body
        assert PROVISIONAL in _html(message)


def test_a_rating_that_is_not_established_is_called_provisional() -> None:
    """As on the rating card, also once a replay took every live update."""
    player = verified_player()
    replayed(player, 3.5, matches_played=1, established=False)

    run_notices()

    [message] = mail.outbox
    assert RatingState.objects.get(player=player).provisional is False
    assert PROVISIONAL in message.body
    assert PROVISIONAL in _html(message)


def test_a_first_rating_is_called_one() -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)

    run_notices()

    [message] = mail.outbox
    assert "Doubles\nFirst rating: 3.50\n" in message.body
    assert "First rating: 3.50" in _html(message)


def test_two_ratings_share_one_email_with_a_plural_subject() -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    replayed(player, 3.1, matches_played=1, rating_format="singles")

    run_notices()

    [message] = mail.outbox
    assert message.subject == "Your OPEN demonstration ratings changed"
    assert "Your OPEN ratings changed." in message.body
    assert "Doubles\nFirst rating: 3.50" in message.body
    assert "Singles\nFirst rating: 3.10" in message.body
    assert "These are demonstration ratings, not official OPEN" in message.body
    assert_clean_message(message)


def test_the_demonstration_label_follows_the_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notices, "DEMONSTRATION_RATINGS", False)
    player = verified_player()
    replayed(player, 3.5, matches_played=1)

    run_notices()

    [message] = mail.outbox
    assert schemas.DEMONSTRATION_RATINGS is True
    assert message.subject == "Your OPEN rating changed"
    assert "demonstration" not in message.body + _html(message)


PILOT_ONE = (
    "Your pilot rating is calculated from your real matches. Every match that "
    "counts helps build and improve OPEN, and your confirmed matches will count "
    "when official ratings launch. Your number may change as we refine the system."
)
PILOT_TWO = (
    "Your pilot ratings are calculated from your real matches. Every match that "
    "counts helps build and improve OPEN, and your confirmed matches will count "
    "when official ratings launch. Your numbers may change as we refine the system."
)


def _assert_only_pilot_words(message: Any) -> None:
    """No old label, and nothing that calls a pilot rating OPEN's own."""
    for text in (message.subject, message.body, _html(message)):
        assert "demonstration" not in text.lower()
        assert "open rating" not in text.lower()


def test_the_pilot_email_says_pilot_rating(settings: Settings) -> None:
    settings.PILOT_OPEN = True
    player = verified_player()
    _told(player)
    replayed(player, 3.514, matches_played=2, reliability=41.5, established=True)

    run_notices()

    [message] = mail.outbox
    code = player.public_code
    front = django_settings.FRONTEND_URL
    assert message.subject == "Your pilot rating changed"
    assert message.body == (
        "OPEN\n\n"
        "Your pilot rating changed.\n\n"
        "Doubles\n"
        "3.42 to 3.51\n"
        "Reliability: Building\n\n"
        f"{PILOT_ONE}\n\n"
        f"See your ratings: {front}/players/{code}\n\n"
        "You received this email because your pilot rating changed. You can "
        f"turn off rating change emails in your settings: {front}/settings\n"
        "This is an automated message from OPEN, the Open Pickleball "
        "Evaluation Network."
    )
    html = _html(message)
    for text in (
        "<title>Your pilot rating changed</title>",
        ">Your pilot rating changed.</p>",
        f">{PILOT_ONE}</p>",
        "You received this email because your pilot rating changed.",
        "3.42 to 3.51",
        "Reliability: Building",
    ):
        assert text in html
    _assert_only_pilot_words(message)
    assert_clean_message(message)


def test_the_pilot_email_with_two_ratings_is_plural(settings: Settings) -> None:
    settings.PILOT_OPEN = True
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    replayed(player, 3.1, matches_played=1, rating_format="singles")

    run_notices()

    [message] = mail.outbox
    html = _html(message)
    assert message.subject == "Your pilot ratings changed"
    assert "OPEN\n\nYour pilot ratings changed.\n\n" in message.body
    assert f"\n\n{PILOT_TWO}\n\nSee your ratings: " in message.body
    assert "<title>Your pilot ratings changed</title>" in html
    assert ">Your pilot ratings changed.</p>" in html
    assert f">{PILOT_TWO}</p>" in html
    for text in (message.body, html):
        assert "because your pilot ratings changed." in text
    _assert_only_pilot_words(message)
    assert_clean_message(message)


def test_without_the_label_the_pilot_changes_no_email(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``PILOT_OPEN`` words a label. Official ratings have none."""
    settings.PILOT_OPEN = True
    monkeypatch.setattr(notices, "DEMONSTRATION_RATINGS", False)
    player = verified_player()
    replayed(player, 3.5, matches_played=1)

    run_notices()

    [message] = mail.outbox
    assert message.subject == "Your OPEN rating changed"
    assert "Your OPEN rating changed.\n\n" in message.body
    text = (message.body + _html(message)).lower()
    assert "demonstration" not in text
    assert "pilot" not in text


def test_the_email_names_nobody_and_no_match_or_category() -> None:
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    match, players = saved_match(
        event=event,
        players={
            Team.A: [
                verified_player(gender_division=GenderDivision.MENS),
                verified_player(gender_division=GenderDivision.MENS),
            ],
            Team.B: [
                verified_player(gender_division=GenderDivision.MENS),
                verified_player(gender_division=GenderDivision.MENS),
            ],
        },
    )
    update_ratings_for_match(match.pk)
    everyone = [*players[Team.A], *players[Team.B]]

    run_notices()

    assert len(mail.outbox) == 4
    for message in mail.outbox:
        text = f"{message.subject}{message.body}{_html(message)}"
        [me] = [p for p in everyone if [p.account.email] == message.to]
        for player in everyone:
            assert player.display_name not in text
            assert player.account.email not in text
            if player != me:
                assert str(player.public_code) not in text
        for hidden in (
            str(match.public_code),
            str(event.public_code),
            str(event.organizer.public_code),
            event.name,
            event.organizer.name,
            "Men",
            "men's",
            "Mixed",
        ):
            assert hidden not in text


# At most one a day.


def test_a_second_run_the_same_day_sends_nothing() -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    run_notices()

    again = run_notices()
    replayed(player, 3.7, matches_played=2)
    after_a_change = run_notices()

    assert len(mail.outbox) == 1
    assert (again.sent, after_a_change.sent) == (0, 0)
    assert _used() == 1
    notice = RatingNotice.objects.get(player=player)
    assert notice.sent_on == DAY
    assert notice.doubles_since is not None


def test_a_change_after_the_email_waits_for_the_next_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    run_notices()
    replayed(player, 3.7, matches_played=2)

    _set_day(monkeypatch, NEXT_DAY)
    run_notices()

    assert len(mail.outbox) == 2
    assert "3.50 to 3.70" in mail.outbox[1].body


def test_a_runner_with_an_old_list_sends_nothing_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    listed = notices._waiting()
    run_notices()
    replayed(player, 3.7, matches_played=2)
    monkeypatch.setattr(notices, "_waiting", lambda: listed)

    result = run_notices()

    assert len(mail.outbox) == 1
    assert (result.sent, result.dropped, result.failed) == (0, 0, 0)
    assert _used() == 1


# What is checked again at send time.


def _opt_out(player: Player) -> None:
    Player.objects.filter(pk=player.pk).update(rating_change_emails=False)


def _deactivate(player: Player) -> None:
    User.objects.filter(pk=player.account_id).update(is_active=False)


def _unverify(player: Player) -> None:
    EmailAddress.objects.filter(user=player.account).update(verified=False)


def _verify_only_another(player: Player) -> None:
    EmailAddress.objects.filter(user=player.account).update(
        email="made-up-old-address@example.org"
    )


def _placeholder(player: Player) -> None:
    address = deleted_email()
    User.objects.filter(pk=player.account_id).update(email=address)
    EmailAddress.objects.filter(user=player.account).update(email=address)


def _lose_the_rating(player: Player) -> None:
    models.Model.delete(RatingState.objects.get(player=player))


@pytest.mark.parametrize(
    "change",
    [
        _opt_out,
        _deactivate,
        _unverify,
        _verify_only_another,
        _placeholder,
        _lose_the_rating,
    ],
)
def test_a_notice_nobody_should_get_is_dropped(
    change: Callable[[Player], None],
) -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    change(player)

    result = run_notices()

    assert mail.outbox == []
    assert (result.sent, result.dropped) == (0, 1)
    assert _used() == 0
    notice = RatingNotice.objects.get(player=player)
    assert (notice.singles_since, notice.doubles_since) == (None, None)
    assert (notice.waiting_since, notice.sent_on) == (None, None)


def test_a_change_under_two_decimals_sends_nothing() -> None:
    player = verified_player()
    _told(player, 3.421)
    replayed(player, 3.419, matches_played=2)

    result = run_notices()

    assert mail.outbox == []
    assert (result.sent, result.dropped) == (0, 1)
    assert RatingNotice.objects.get(player=player).sent_on is None


def test_only_the_rating_that_shows_a_change_is_listed() -> None:
    player = verified_player()
    _told(player, 3.421)
    replayed(player, 3.419, matches_played=2)
    replayed(player, 3.1, matches_played=1, rating_format="singles")

    run_notices()

    [message] = mail.outbox
    assert message.subject == "Your OPEN demonstration rating changed"
    assert "Doubles" not in message.body


# The flag.


def test_turning_the_flag_off_forgets_what_waited(settings: Settings) -> None:
    player = verified_player()
    replayed(player, 3.5, matches_played=1)
    settings.RATING_CHANGE_EMAILS_ENABLED = False

    result = run_notices()
    settings.RATING_CHANGE_EMAILS_ENABLED = True
    run_notices()

    assert (result.sent, result.dropped) == (0, 1)
    assert mail.outbox == []
    assert RatingNotice.objects.get(player=player).waiting_since is None


# The daily budget.


def test_rating_emails_wait_for_the_budget_oldest_first(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.EMAIL_DAILY_BUDGET = 3
    settings.EMAIL_DIGEST_RESERVE = 2
    players = [verified_player() for _ in range(3)]
    for player in players:
        replayed(player, 3.5, matches_played=1)
    # The last player waited longest, whatever the row ids say.
    RatingNotice.objects.filter(player=players[2]).update(
        waiting_since=datetime(2026, 1, 1, tzinfo=UTC)
    )

    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        result = run_notices()

    assert [m.to for m in mail.outbox] == [[players[2].account.email]]
    assert (result.sent, result.deferred, result.dropped) == (1, 2, 0)
    assert _used() == 1
    assert "Rating change emails deferred: 2 accounts waiting" in caplog.text
    waiting = RatingNotice.objects.filter(waiting_since__isnull=False)
    assert waiting.count() == 2

    # An account email still goes out.
    with TestCase.captureOnCommitCallbacks(execute=True):
        queue_email(
            EmailMessage("Made up", "Made up", "a@example.org", ["b@example.org"]),
            template="made/up",
        )
    assert mail.outbox[-1].to == ["b@example.org"]

    _set_day(monkeypatch, NEXT_DAY)
    assert run_notices().sent == 1


def test_without_the_cache_every_notice_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(2):
        replayed(verified_player(), 3.5, matches_played=1)

    def unavailable() -> date | None:
        raise budget.BudgetUnavailable

    monkeypatch.setattr(budget, "reserve_digest_send", unavailable)
    result = run_notices()

    assert mail.outbox == []
    assert (result.sent, result.deferred, result.failed) == (0, 2, 0)
    assert RatingNotice.objects.filter(waiting_since__isnull=False).count() == 2


def test_one_failure_gives_its_send_back_and_the_rest_go_out(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = verified_player(), verified_player()
    for player in (first, second):
        replayed(player, 3.5, matches_played=1)

    def fail_for_first(message: Any, **kwargs: Any) -> QueuedEmail:
        if message.to == [first.account.email]:
            raise RuntimeError(f"made-up secret {message.to}")
        return queue_email(message, **kwargs)

    monkeypatch.setattr(notices, "queue_email", fail_for_first)
    with caplog.at_level(logging.WARNING, logger="apps.ratings.notices"):
        result = run_notices()

    assert [m.to for m in mail.outbox] == [[second.account.email]]
    assert (result.sent, result.failed) == (1, 1)
    assert _used() == 1
    assert RatingNotice.objects.get(player=first).waiting_since is not None
    assert RatingNotice.objects.get(player=first).sent_on is None
    assert caplog.messages == [
        f"Could not send the rating notice for player {first.pk} (RuntimeError)."
    ]


def test_the_soft_time_limit_stops_the_run_and_gives_the_send_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for _ in range(2):
        replayed(verified_player(), 3.5, matches_played=1)

    def out_of_time(*args: Any, **kwargs: Any) -> QueuedEmail:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(notices, "queue_email", out_of_time)
    with pytest.raises(SoftTimeLimitExceeded):
        run_notices()

    assert _used() == 0
    assert RatingNotice.objects.filter(waiting_since__isnull=False).count() == 2


# A rating change that arrives while the email is being sent.


def _lock_waiters() -> int:
    with connection.cursor() as cursor:
        # Inside a transaction Postgres keeps the first answer until this.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE wait_event_type = 'Lock' AND datname = current_database()"
        )
        return int(cursor.fetchone()[0])


@pytest.mark.django_db(transaction=True)
def test_a_change_that_arrives_during_the_send_waits_for_the_next_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The change finds its marker already set and the sender is about to
    clear it: it must wait for the notice, or nobody would hear of it."""
    player = verified_player()
    make_history(player, rating=3.42, matches_played=1)
    second = make_history(player, rating=3.51, matches_played=2)
    state = make_state(player, rating=3.51, matches_played=2)
    before = RatingState(player=player, **state_values(rating=3.42, matches_played=1))
    notices.note_rating_change(second, before, state)
    errors: list[BaseException] = []

    def change() -> None:
        try:
            with transaction.atomic():
                previous = RatingState(
                    player=player, **state_values(rating=3.51, matches_played=2)
                )
                third = make_history(player, rating=3.6, matches_played=3)
                state.rating, state.matches_played = 3.6, 3
                state.save()
                notices.note_rating_change(third, previous, state)
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    changing = threading.Thread(target=change)

    def queue_once_the_change_waits(message: Any, **kwargs: Any) -> QueuedEmail:
        changing.start()
        deadline = time.monotonic() + WAIT_SECONDS
        while _lock_waiters() == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _lock_waiters() == 1
        return queue_email(message, **kwargs)

    monkeypatch.setattr(notices, "queue_email", queue_once_the_change_waits)
    result = notices.send_rating_notices()
    changing.join(timeout=WAIT_SECONDS * 2)

    assert errors == []
    assert (result.sent, result.failed) == (1, 0)
    [message] = mail.outbox
    assert "3.42 to 3.51" in message.body
    notice = RatingNotice.objects.select_related("doubles_since").get(player=player)
    assert notice.sent_on == DAY
    assert notice.doubles_since is not None
    assert notice.doubles_since.matches_played == 3
