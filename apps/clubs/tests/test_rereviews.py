"""Re-reviews of verified Organizers (#394, ADR 0064 as amended).

A verified Organizer, trial included, goes back into the moderators'
review queue when an admin member is added through self-service (an
accepted admin invite or a promotion to admin), or when the flag check
counts ``ORGANIZER_REREVIEW_FLAG_COUNT`` unusual submission flags on its
Events' matches in the window. At most one is open per Organizer. A
moderator clears it with a reason; an unverify closes it. A re-review
changes nothing else. Made-up data only.
"""

from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import rereviews
from apps.clubs.models import (
    MemberRole,
    Organizer,
    OrganizerRereview,
    RereviewTrigger,
)
from apps.clubs.rereviews import (
    NotAllowedToClearRereview,
    clear_rereview,
    open_flag_rereviews,
    rereview_flag_count,
)
from apps.clubs.self_service import accept_invite, change_member_role, invite_member
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.emails.models import QueuedEmail
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

REASON = "Made-up moderator reason."


def _account(*, mfa: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _admin_of(organizer: Organizer) -> User:
    account = _account()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _invite_key(organizer: Organizer, admin: User, email: str, role: str) -> str:
    invite_member(organizer.pk, actor=admin, email=email, role=role)
    body = QueuedEmail.objects.filter(to=email).latest("pk").body
    return body.split("/organizer/invites/")[1].split()[0]


def _after(event: AuditEvent) -> dict[str, object]:
    assert isinstance(event.after, dict)
    return event.after


def _events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _flags(organizer: Organizer, count: int, *, at: object = None) -> None:
    """``count`` signal flags on matches of ``organizer``'s Events."""
    event = EventFactory.create(organizer=organizer)
    for _ in range(count):
        match = MatchFactory.create(event=event)
        flag = MatchFlag.objects.create(
            match=match,
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.LARGE_BATCH,
        )
        if at is not None:
            MatchFlag.objects.filter(pk=flag.pk).update(created_at=at)


# Admin added


@pytest.mark.parametrize("trial", [False, True])
def test_an_accepted_admin_invite_on_a_verified_organizer_opens_one(
    trial: bool,
) -> None:
    organizer = verified_organizer(trial=trial)
    admin = _admin_of(organizer)
    invitee = _account(mfa=False)
    key = _invite_key(organizer, admin, invitee.email, MemberRole.ADMIN)

    accept_invite(key, actor=invitee)

    [rereview] = OrganizerRereview.objects.filter(organizer=organizer)
    assert rereview.trigger == RereviewTrigger.ADMIN_ADDED
    assert rereview.is_open
    assert rereview.flag_count is None
    [event] = _events(AuditAction.ORGANIZER_REREVIEW_OPEN)
    assert event.actor_user_id is None
    assert event.after == {
        "organizer": organizer.public_code,
        "trigger": "admin_added",
        "flag_count": None,
    }


def test_a_match_manager_invite_opens_none() -> None:
    organizer = verified_organizer()
    admin = _admin_of(organizer)
    invitee = _account(mfa=False)
    key = _invite_key(organizer, admin, invitee.email, MemberRole.MATCH_MANAGER)

    accept_invite(key, actor=invitee)

    assert not OrganizerRereview.objects.exists()


def test_an_admin_invite_on_an_unverified_organizer_opens_none() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    invitee = _account(mfa=False)
    key = _invite_key(organizer, admin, invitee.email, MemberRole.ADMIN)

    accept_invite(key, actor=invitee)

    assert not OrganizerRereview.objects.exists()


def test_a_promotion_to_admin_opens_one() -> None:
    organizer = verified_organizer()
    admin = _admin_of(organizer)
    other = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=other)

    change_member_role(
        organizer.pk, other.player.public_code, actor=admin, role=MemberRole.ADMIN
    )

    [rereview] = OrganizerRereview.objects.filter(organizer=organizer)
    assert rereview.trigger == RereviewTrigger.ADMIN_ADDED


def test_an_unchanged_admin_role_and_a_demotion_open_none() -> None:
    organizer = verified_organizer()
    admin = _admin_of(organizer)
    other = _admin_of(organizer)

    change_member_role(
        organizer.pk, other.player.public_code, actor=admin, role=MemberRole.ADMIN
    )
    change_member_role(
        organizer.pk,
        other.player.public_code,
        actor=admin,
        role=MemberRole.MATCH_MANAGER,
    )

    assert not OrganizerRereview.objects.exists()


def test_a_promotion_on_an_unverified_organizer_opens_none() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    other = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=other)

    change_member_role(
        organizer.pk, other.player.public_code, actor=admin, role=MemberRole.ADMIN
    )

    assert not OrganizerRereview.objects.exists()


def test_a_second_trigger_while_one_is_open_adds_nothing() -> None:
    """No second Re-review and no second open event. Flags only store their
    count on this one (``test_rereview_later_flags.py``)."""
    organizer = verified_organizer()
    admin = _admin_of(organizer)
    first, second = _account(), _account()
    for account in (first, second):
        OrganizerMemberFactory.create(organizer=organizer, account=account)

    for account in (first, second):
        change_member_role(
            organizer.pk,
            account.player.public_code,
            actor=admin,
            role=MemberRole.ADMIN,
        )
    _flags(organizer, 3)
    assert open_flag_rereviews() == 0

    assert OrganizerRereview.objects.filter(organizer=organizer).count() == 1
    assert len(_events(AuditAction.ORGANIZER_REREVIEW_OPEN)) == 1


# Unusual flags


def test_two_flags_do_not_open_one_and_three_do() -> None:
    organizer = verified_organizer()
    _flags(organizer, 2)

    assert open_flag_rereviews() == 0
    assert not OrganizerRereview.objects.exists()

    _flags(organizer, 1)
    assert open_flag_rereviews() == 1

    [rereview] = OrganizerRereview.objects.all()
    assert rereview.trigger == RereviewTrigger.UNUSUAL_FLAGS
    assert rereview.flag_count == 3
    [event] = _events(AuditAction.ORGANIZER_REREVIEW_OPEN)
    assert event.after == {
        "organizer": organizer.public_code,
        "trigger": "unusual_flags",
        "flag_count": 3,
    }


def test_a_second_run_opens_nothing_more() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)

    assert open_flag_rereviews() == 1
    assert open_flag_rereviews() == 0

    assert OrganizerRereview.objects.count() == 1
    assert len(_events(AuditAction.ORGANIZER_REREVIEW_OPEN)) == 1


@override_settings(ORGANIZER_REREVIEW_FLAG_COUNT=5)
def test_the_threshold_comes_from_the_setting() -> None:
    organizer = verified_organizer()
    _flags(organizer, 4)

    assert open_flag_rereviews() == 0

    _flags(organizer, 1)
    assert open_flag_rereviews() == 1


def test_flags_outside_the_window_do_not_count() -> None:
    organizer = verified_organizer()
    Organizer.objects.filter(pk=organizer.pk).update(
        verified_at=timezone.now() - timedelta(days=400)
    )
    _flags(organizer, 3, at=timezone.now() - timedelta(days=91))

    assert rereview_flag_count(organizer, now=timezone.now()) == 0
    assert open_flag_rereviews() == 0


def test_flags_before_the_current_verification_do_not_count() -> None:
    organizer = verified_organizer()
    assert organizer.verified_at is not None
    _flags(organizer, 3, at=organizer.verified_at - timedelta(minutes=1))

    assert open_flag_rereviews() == 0


def test_flags_before_the_last_cleared_rereview_do_not_count() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    assert open_flag_rereviews() == 1
    rereview = OrganizerRereview.objects.get()
    assert clear_rereview(rereview, actor=_moderator(), reason=REASON)

    assert open_flag_rereviews() == 0

    _flags(organizer, 3)
    assert open_flag_rereviews() == 1


def test_another_organizers_flags_do_not_count() -> None:
    organizer = verified_organizer()
    other = verified_organizer()
    _flags(other, 3)

    assert rereview_flag_count(organizer, now=timezone.now()) == 0
    open_flag_rereviews()

    assert not OrganizerRereview.objects.filter(organizer=organizer).exists()


def test_an_unverified_organizer_is_never_counted() -> None:
    organizer = OrganizerFactory.create()
    _flags(organizer, 5)

    assert open_flag_rereviews() == 0
    assert not OrganizerRereview.objects.exists()


def test_a_possible_duplicate_flag_is_not_a_signal() -> None:
    organizer = verified_organizer()
    _flags(organizer, 2)
    event = EventFactory.create(organizer=organizer)
    first = MatchFactory.create(event=event)
    second = MatchFactory.create(event=event)
    MatchFlag.objects.create(
        match=second, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=first
    )

    assert open_flag_rereviews() == 0


# Clearing


def test_a_moderator_clears_one_with_a_reason_and_one_event() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    open_flag_rereviews()
    rereview = OrganizerRereview.objects.get()
    moderator = _moderator()

    assert clear_rereview(rereview, actor=moderator, reason=REASON)

    rereview.refresh_from_db()
    assert rereview.closed_at is not None
    assert rereview.close_rule == "moderator"
    [event] = _events(AuditAction.ORGANIZER_REREVIEW_CLOSE)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.before == {"closed_at": None, "close_rule": ""}
    assert _after(event)["close_rule"] == "moderator"
    assert _after(event)["closed_at"] is not None


def test_clearing_twice_records_once() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    open_flag_rereviews()
    rereview = OrganizerRereview.objects.get()
    moderator = _moderator()

    assert clear_rereview(rereview, actor=moderator, reason=REASON)
    assert not clear_rereview(rereview, actor=moderator, reason=REASON)

    assert len(_events(AuditAction.ORGANIZER_REREVIEW_CLOSE)) == 1


def test_clearing_needs_a_reason() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    open_flag_rereviews()
    rereview = OrganizerRereview.objects.get()

    with pytest.raises(ValueError, match="Give a reason"):
        clear_rereview(rereview, actor=_moderator(), reason="  ")

    rereview.refresh_from_db()
    assert rereview.is_open
    assert not _events(AuditAction.ORGANIZER_REREVIEW_CLOSE)


def test_a_member_moderator_and_a_non_moderator_may_not_clear() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    open_flag_rereviews()
    rereview = OrganizerRereview.objects.get()
    member_moderator = _moderator()
    OrganizerMemberFactory.create(organizer=organizer, account=member_moderator)

    for actor in (member_moderator, UserFactory.create()):
        with pytest.raises(NotAllowedToClearRereview):
            clear_rereview(rereview, actor=actor, reason=REASON)

    rereview.refresh_from_db()
    assert rereview.is_open


# Unverify


def test_unverify_closes_the_open_rereview_with_its_reason() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    open_flag_rereviews()
    moderator = _moderator()

    unverify_organizer(organizer, actor=moderator, reason=REASON)

    rereview = OrganizerRereview.objects.get()
    assert rereview.closed_at is not None
    assert rereview.close_rule == "organizer_unverified"
    [event] = _events(AuditAction.ORGANIZER_REREVIEW_CLOSE)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert _after(event)["close_rule"] == "organizer_unverified"


def test_unverify_with_none_open_records_no_close() -> None:
    organizer = verified_organizer()

    unverify_organizer(organizer, actor=_moderator(), reason=REASON)

    assert not _events(AuditAction.ORGANIZER_REREVIEW_CLOSE)


# Nothing else changes


def test_a_rereview_changes_no_organizer_match_or_flag_field() -> None:
    organizer = verified_organizer()
    _flags(organizer, 3)
    before_org = Organizer.objects.filter(pk=organizer.pk).values().get()
    before_flags = list(MatchFlag.objects.order_by("pk").values())
    before_matches = list(
        MatchFlag.objects.order_by("pk").values_list(
            "match__status", "match__organizer_trial"
        )
    )

    open_flag_rereviews()
    clear_rereview(OrganizerRereview.objects.get(), actor=_moderator(), reason=REASON)

    assert Organizer.objects.filter(pk=organizer.pk).values().get() == before_org
    assert list(MatchFlag.objects.order_by("pk").values()) == before_flags
    assert (
        list(
            MatchFlag.objects.order_by("pk").values_list(
                "match__status", "match__organizer_trial"
            )
        )
        == before_matches
    )


def test_a_database_error_on_one_organizer_is_counted_and_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import DatabaseError

    first = verified_organizer()
    second = verified_organizer()
    _flags(first, 3)
    _flags(second, 3)
    real = rereviews._open_one

    def broken(candidate: Organizer, count: int, now: object) -> bool:
        if candidate.pk == first.pk:
            raise DatabaseError("made-up")
        return real(candidate, count, now)  # type: ignore[arg-type]

    monkeypatch.setattr(rereviews, "_open_one", broken)

    with pytest.raises(rereviews.RereviewOpenFailed) as raised:
        open_flag_rereviews()

    assert raised.value.failed == 1
    assert OrganizerRereview.objects.filter(organizer=second).count() == 1
    assert not OrganizerRereview.objects.filter(organizer=first).exists()
