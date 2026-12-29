"""A moderator renames, takes down, and puts back a Club (#888, ADR 0171).

Each needs a reason and a moderator who is no admin of the Club, and
records one Audit Event that never holds the Club's name. A take down
closes the Club's open reports. The Club's admins are told of a rename and
a take down, and never of a report. No match or rating changes. Made-up
data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import club_moderation
from apps.clubs.club_moderation import (
    NotAllowedToModerate,
    put_back_club,
    rename_club,
    take_down_club,
)
from apps.clubs.club_self_service import MODERATOR_NAME_MESSAGE, update_club
from apps.clubs.models import Club, ClubReport
from apps.clubs.self_service import Conflict
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubReportFactory,
    ClubRoleFactory,
    taken_down_club,
)
from apps.clubs.tests.moderators import moderator
from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db

OLD_NAME = "Made-up Rude Club"
NEW_NAME = "Made-up Riverside Club"
REASON = "Made-up moderator reason."
CLUB_ACTIONS = (
    AuditAction.CLUB_RENAME,
    AuditAction.CLUB_TAKE_DOWN,
    AuditAction.CLUB_PUT_BACK,
    AuditAction.CLUB_REPORT_CLOSE,
)

Act = Callable[..., bool]


def _rename(club: Club, *, actor: Any, reason: str = REASON) -> bool:
    return rename_club(club.pk, actor=actor, reason=reason, name=NEW_NAME)


def _take_down(club: Club, *, actor: Any, reason: str = REASON) -> bool:
    return take_down_club(club.pk, actor=actor, reason=reason)


def _put_back(club: Club, *, actor: Any, reason: str = REASON) -> bool:
    return put_back_club(club.pk, actor=actor, reason=reason)


ACTS = [(_rename, False), (_take_down, False), (_put_back, True)]


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create(name=OLD_NAME)
    return made


def _club(taken_down: bool) -> Club:
    if taken_down:
        return taken_down_club(name=OLD_NAME)
    made: Club = ClubFactory.create(name=OLD_NAME)
    return made


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action__in=CLUB_ACTIONS).order_by("pk"))


def test_a_rename_changes_and_locks_the_name(club: Club) -> None:
    actor = moderator()

    assert _rename(club, actor=actor) is True

    club.refresh_from_db()
    assert club.name == NEW_NAME
    assert club.name_locked is True
    assert club.taken_down_at is None
    (event,) = _events()
    assert event.action == AuditAction.CLUB_RENAME
    assert event.actor_user_id == actor.pk
    assert event.target_object_id == str(club.pk)
    assert event.before == {"name_locked": False}
    assert event.after == {"fields": ["name"], "name_locked": True}
    assert event.reason == REASON


def test_a_second_rename_records_only_the_name(club: Club) -> None:
    actor = moderator()
    _rename(club, actor=actor)

    assert rename_club(club.pk, actor=actor, reason=REASON, name=OLD_NAME) is True

    event = _events()[-1]
    assert not event.before
    assert event.after == {"fields": ["name"]}


def test_a_rename_to_the_same_name_does_nothing(club: Club) -> None:
    assert (
        rename_club(club.pk, actor=moderator(), reason=REASON, name=f" {OLD_NAME} ")
        is False
    )

    club.refresh_from_db()
    assert club.name_locked is False
    assert not _events()


@pytest.mark.parametrize("name", ["", "   ", "x" * 201, "Made-up\x00Club"])
def test_a_bad_name_is_refused(club: Club, name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        rename_club(club.pk, actor=moderator(), reason=REASON, name=name)

    assert set(caught.value.message_dict) == {"name"}
    club.refresh_from_db()
    assert club.name == OLD_NAME
    assert not _events()


def test_a_rename_works_when_the_club_is_named_and_taken_down() -> None:
    club = ClubFactory.create(name=OLD_NAME)
    PlayerFactory.create(home_club=club)
    MatchFactory.create(club=club)
    Club.objects.filter(pk=club.pk).update(taken_down_at=timezone.now())
    report = ClubReportFactory.create(club=club)

    assert _rename(club, actor=moderator()) is True

    club.refresh_from_db()
    assert club.name == NEW_NAME
    assert club.taken_down_at is not None
    report.refresh_from_db()
    assert report.is_open


def test_an_admin_cannot_rename_it_back(club: Club) -> None:
    admin = UserFactory.create()
    enroll_totp(admin)
    ClubRoleFactory.create(club=club, account=admin)
    # Named by a match too: the moderator's rule is told first.
    MatchFactory.create(club=club)
    _rename(club, actor=moderator())

    with pytest.raises(Conflict) as caught:
        update_club(club.pk, actor=admin, name=OLD_NAME)

    assert caught.value.code == ConflictCode.NAME_LOCKED
    assert str(caught.value) == MODERATOR_NAME_MESSAGE
    assert update_club(club.pk, actor=admin, city="Made-up City") is True
    club.refresh_from_db()
    assert (club.name, club.city) == (NEW_NAME, "Made-up City")


def test_a_take_down_closes_the_open_reports(club: Club) -> None:
    actor = moderator()
    first, second = ClubReportFactory.create_batch(2, club=club)
    elsewhere = ClubReportFactory.create()

    assert _take_down(club, actor=actor) is True

    club.refresh_from_db()
    assert club.taken_down_at is not None
    assert club.name == OLD_NAME
    assert list(ClubReport.objects.filter(closed_at__isnull=True)) == [elsewhere]
    taken, *closes = _events()
    assert taken.action == AuditAction.CLUB_TAKE_DOWN
    assert taken.before == {"taken_down_at": None}
    assert taken.after is not None
    assert set(taken.after) == {"taken_down_at"}
    assert [event.target_object_id for event in closes] == [
        str(first.pk),
        str(second.pk),
    ]
    for event in closes:
        assert event.after is not None
        assert event.after["rule"] == "club_taken_down"
        assert event.actor_user_id == actor.pk
        assert event.reason == REASON


def test_a_put_back_shows_it_and_reopens_no_report(club: Club) -> None:
    actor = moderator()
    ClubReportFactory.create(club=club)
    _take_down(club, actor=actor)

    assert _put_back(club, actor=actor) is True

    club.refresh_from_db()
    assert club.taken_down_at is None
    assert not ClubReport.objects.filter(closed_at__isnull=True).exists()
    event = _events()[-1]
    assert event.action == AuditAction.CLUB_PUT_BACK
    assert event.before is not None
    assert event.before["taken_down_at"] is not None
    assert event.after == {"taken_down_at": None}


@pytest.mark.parametrize(
    ("act", "taken_down"), [(_take_down, True), (_put_back, False)]
)
def test_nothing_to_change_records_nothing(
    act: Act,
    taken_down: bool,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    club = _club(taken_down)
    ClubRoleFactory.create(club=club)

    with django_capture_on_commit_callbacks(execute=True):
        assert act(club, actor=moderator()) is False

    assert not _events()
    assert not mailoutbox


def _admin_moderator(club: Club) -> User:
    account = moderator()
    ClubRoleFactory.create(club=club, account=account)
    return account


@pytest.mark.parametrize(("act", "taken_down"), ACTS)
@pytest.mark.parametrize(
    "actor",
    [
        lambda club: UserFactory.create(),
        lambda club: AnonymousUser(),
        lambda club: moderator(is_active=False),
        _admin_moderator,
    ],
    ids=["no permission", "anonymous", "inactive", "admin of the Club"],
)
def test_others_are_refused(
    act: Act, taken_down: bool, actor: Callable[[Club], Any]
) -> None:
    club = _club(taken_down)
    stored = Club.objects.filter(pk=club.pk).values().get()

    with pytest.raises(NotAllowedToModerate):
        act(club, actor=actor(club))

    assert Club.objects.filter(pk=club.pk).values().get() == stored
    assert not _events()


@pytest.mark.parametrize(("act", "taken_down"), ACTS)
def test_the_actor_rule_is_read_again_under_the_lock(
    act: Act, taken_down: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A moderator who became an admin of the Club after the first check."""
    club = _club(taken_down)
    answers = iter([True, False])
    monkeypatch.setattr(
        club_moderation, "may_moderate_club", lambda actor, club_id: next(answers)
    )

    with pytest.raises(NotAllowedToModerate):
        act(club, actor=moderator())

    assert not _events()


@pytest.mark.parametrize(("act", "taken_down"), ACTS)
@pytest.mark.parametrize("reason", ["", "  ", "x" * 1001])
def test_a_reason_is_needed(act: Act, taken_down: bool, reason: str) -> None:
    club = _club(taken_down)

    with pytest.raises(ValueError, match="Give a reason"):
        act(club, actor=moderator(), reason=reason)

    assert not _events()


def test_no_event_holds_the_name(club: Club) -> None:
    actor = moderator()
    ClubReportFactory.create(club=club)

    _rename(club, actor=actor)
    _take_down(club, actor=actor)
    _put_back(club, actor=actor)

    events = _events()
    assert len(events) == 4
    for event in events:
        text = f"{event.before}{event.after}{event.reason}{event}"
        assert OLD_NAME not in text
        assert NEW_NAME not in text


def test_admins_are_told_of_a_rename_and_a_take_down(
    club: Club,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    admins = [ClubRoleFactory.create(club=club).account for _ in range(2)]
    ClubRoleFactory.create(club=club, account=UserFactory.create(is_active=False))
    ClubReportFactory.create(club=club)
    actor = moderator()
    texts = []
    for act in (_rename, _take_down, _put_back):
        mailoutbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            assert act(club, actor=actor) is True
        told = sorted(address for mail in mailoutbox for address in mail.to)
        expected = [] if act is _put_back else sorted(a.email for a in admins)
        assert told == expected
        texts += [
            f"{mail.subject} {mail.body} {mail.alternatives}" for mail in mailoutbox
        ]

    assert len(texts) == 4
    for text in texts:
        assert club.public_code in text
        assert "security@" in text
        # Never that anyone reported it, why, who acted, or the name.
        assert "report" not in text.lower()
        assert REASON not in text
        assert OLD_NAME not in text
        assert NEW_NAME not in text
        assert actor.email not in text


def test_no_match_or_rating_changes(club: Club) -> None:
    MatchFactory.create(club=club)
    actor = moderator()

    def rows() -> list[object]:
        return [
            list(model.objects.order_by("pk").values())
            for model in (Match, RatingState)
        ]

    before = rows()
    for act in (_rename, _take_down, _put_back):
        act(club, actor=actor)

    assert rows() == before
