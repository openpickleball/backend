"""Reporting a Club and closing its reports (#888, ADR 0171).

Any active Account with a Player reports a shown Club, once while the
report is open. A moderator closes a report with a reason. Each create and
close records one Audit Event. A report changes nothing else, and nobody at
the Club learns of it. Made-up data only.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.club_reports import (
    ClubReportExists,
    ClubReportRefused,
    NotAllowedToModerate,
    close_club_report,
    report_club,
)
from apps.clubs.models import Club, ClubOrganizerGrant, ClubReport, ClubReportReason
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubOrganizerGrantFactory,
    ClubReportFactory,
    ClubRoleFactory,
    taken_down_club,
    verified_organizer,
    verify_login_address,
)
from apps.clubs.tests.moderators import moderator
from apps.emails.models import QueuedEmail
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.exports.builder import build_export
from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

NOW = 1_800_000_000.0
REASON = "Made-up moderator reason."
NAME = "Made-up Riverside Club"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _pinned_throttles(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))
    yield
    cache.clear()


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create(name=NAME)
    return made


def _reporter() -> User:
    account: User = PlayerFactory.create().account
    return account


def _post(account: User, code: str, body: object = None) -> Any:
    client = Client()
    client.force_login(account)
    return client.post(
        f"/api/v1/clubs/{code}/reports",
        json.dumps({"reason": "duplicate"} if body is None else body),
        content_type="application/json",
    )


def _events(action: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


# The service


def test_a_report_is_stored_with_one_event(club: Club) -> None:
    account = _reporter()

    report = report_club(club.pk, actor=account, reason=ClubReportReason.DUPLICATE)

    stored = ClubReport.objects.get()
    assert (stored.pk, stored.club_id, stored.reporter_id) == (
        report.pk,
        club.pk,
        account.pk,
    )
    assert stored.is_open
    (event,) = _events(AuditAction.CLUB_REPORT_CREATE)
    assert event.actor_user_id == account.pk
    assert event.target_object_id == str(report.pk)
    assert event.after == {"reason": "duplicate", "club": club.public_code}
    assert NAME not in f"{event.before}{event.after}{event.reason}"


@pytest.mark.parametrize("reason", ["", "made_up", None, 5])
def test_an_unknown_reason_is_refused(club: Club, reason: Any) -> None:
    with pytest.raises(ValueError, match="listed reasons"):
        report_club(club.pk, actor=_reporter(), reason=reason)

    assert not ClubReport.objects.exists()


def _no_player(club: Club) -> tuple[int, User]:
    return club.pk, UserFactory.create()


def _inactive(club: Club) -> tuple[int, User]:
    account = _reporter()
    User.objects.filter(pk=account.pk).update(is_active=False)
    return club.pk, account


def _missing_club(club: Club) -> tuple[int, User]:
    return club.pk + 1000, _reporter()


def _taken_down(club: Club) -> tuple[int, User]:
    return taken_down_club().pk, _reporter()


@pytest.mark.parametrize("case", [_no_player, _inactive, _missing_club, _taken_down])
def test_the_service_refuses(
    club: Club, case: Callable[[Club], tuple[int, User]]
) -> None:
    club_id, account = case(club)

    with pytest.raises(ClubReportRefused):
        report_club(club_id, actor=account, reason=ClubReportReason.OTHER)

    assert not ClubReport.objects.exists()
    assert not _events(AuditAction.CLUB_REPORT_CREATE)


def test_a_second_open_report_is_refused_until_a_close(club: Club) -> None:
    account = _reporter()
    report = report_club(club.pk, actor=account, reason=ClubReportReason.OTHER)
    with pytest.raises(ClubReportExists):
        report_club(club.pk, actor=account, reason=ClubReportReason.DUPLICATE)
    assert len(_events(AuditAction.CLUB_REPORT_CREATE)) == 1

    assert close_club_report(report, actor=moderator(), reason=REASON) is True

    report_club(club.pk, actor=account, reason=ClubReportReason.OTHER)
    assert ClubReport.objects.count() == 2


def test_a_moderator_closes_a_report_once(club: Club) -> None:
    report = ClubReportFactory.create(club=club)
    closer = moderator()

    assert close_club_report(report, actor=closer, reason=REASON) is True
    assert close_club_report(report, actor=closer, reason=REASON) is False

    report.refresh_from_db()
    assert report.closed_at is not None
    (event,) = _events(AuditAction.CLUB_REPORT_CLOSE)
    assert event.actor_user_id == closer.pk
    assert event.reason == REASON
    assert event.before == {"closed_at": None}
    assert event.after is not None
    assert set(event.after) == {"closed_at", "rule"}
    assert event.after["rule"] == "moderator"


def _club_admin_moderator(club: Club) -> User:
    account = moderator()
    ClubRoleFactory.create(club=club, account=account)
    return account


def _inactive_moderator(club: Club) -> User:
    return moderator(is_active=False)


@pytest.mark.parametrize(
    "actor",
    [
        lambda club: UserFactory.create(),
        lambda club: AnonymousUser(),
        _inactive_moderator,
        _club_admin_moderator,
    ],
    ids=["no permission", "anonymous", "inactive", "admin of the Club"],
)
def test_others_cannot_close(club: Club, actor: Callable[[Club], Any]) -> None:
    report = ClubReportFactory.create(club=club)

    with pytest.raises(NotAllowedToModerate):
        close_club_report(report, actor=actor(club), reason=REASON)

    report.refresh_from_db()
    assert report.is_open


def test_a_close_needs_a_reason(club: Club) -> None:
    report = ClubReportFactory.create(club=club)

    with pytest.raises(ValueError, match="reason"):
        close_club_report(report, actor=moderator(), reason="  ")

    report.refresh_from_db()
    assert report.is_open


def test_a_report_changes_nothing_else(club: Club) -> None:
    organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    event = EventFactory.create(club=club, organizer=organizer)
    MatchFactory.create(club=club, event=event)

    def rows() -> list[object]:
        return [
            list(model.objects.order_by("pk").values())
            for model in (Club, Event, Match, ClubOrganizerGrant)
        ]

    before = rows()

    report_club(club.pk, actor=_reporter(), reason=ClubReportReason.NOT_A_REAL_CLUB)

    assert rows() == before


# The operation


@pytest.mark.parametrize("reason", ClubReportReason.values)
def test_a_player_reports_a_club(club: Club, reason: str) -> None:
    account = _reporter()

    response = _post(account, club.public_code, {"reason": reason})

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"club", "reason", "created_at"}
    assert (body["club"], body["reason"]) == (club.public_code, reason)
    assert ClubReport.objects.get().reporter_id == account.pk


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"reason": "made-up-MARKER"},
        {"reason": None},
        {"reason": "other", "note": "made-up-MARKER"},
    ],
)
def test_a_bad_body_is_422_with_no_echo(club: Club, body: object) -> None:
    response = _post(_reporter(), club.public_code, body)

    assert response.status_code == 422
    assert "MARKER" not in response.content.decode()
    assert not ClubReport.objects.exists()


def test_the_operation_looks_the_club_up_once(club: Club) -> None:
    account = _reporter()

    with CaptureQueriesContext(connection) as queries:
        assert _post(account, club.public_code).status_code == 201

    lookups = [
        query["sql"]
        for query in queries
        if query["sql"].startswith('SELECT "clubs_club"') and "LIMIT 21" in query["sql"]
    ]
    assert len(lookups) == 1, lookups


def test_a_second_open_report_is_409(club: Club) -> None:
    account = _reporter()
    _post(account, club.public_code)

    response = _post(account, club.public_code)

    assert response.status_code == 409
    assert response.json()["code"] == "report_open"
    assert ClubReport.objects.count() == 1


def test_every_refusal_is_one_404(club: Club) -> None:
    refusals = [
        _post(UserFactory.create(), club.public_code),
        _post(_reporter(), PublicCodePath(CodeType.CLUB).example),
        _post(_reporter(), "not-a-code"),
        _post(_reporter(), taken_down_club().public_code),
        # Not even its own admin reports a taken-down Club.
        _post(
            ClubRoleFactory.create(club=taken_down_club(), account=_reporter()).account,
            Club.objects.latest("pk").public_code,
        ),
    ]

    assert [response.status_code for response in refusals] == [404] * len(refusals)
    assert all(response.json() == NOT_FOUND for response in refusals)
    assert not ClubReport.objects.exists()


def test_signed_out_is_401(club: Club) -> None:
    response = Client().post(
        f"/api/v1/clubs/{club.public_code}/reports",
        {"reason": "other"},
        content_type="application/json",
    )

    assert response.status_code == 401


@override_settings(API_CLUB_REPORT_THROTTLE_PER_DAY=2)
def test_reports_have_their_own_day_limit() -> None:
    account = _reporter()
    for _ in range(2):
        assert _post(account, ClubFactory.create().public_code).status_code == 201

    response = _post(account, ClubFactory.create().public_code)

    assert response.status_code == 429
    assert int(response["Retry-After"]) > 0
    assert _post(_reporter(), ClubFactory.create().public_code).status_code == 201


# Nobody at the Club learns of a report


def _club_admin(club: Club) -> User:
    account = _reporter()
    verify_login_address(account)
    enroll_totp(account)
    ClubRoleFactory.create(club=club, account=account)
    return account


def test_a_club_admin_never_learns_of_a_report(
    club: Club,
    django_capture_on_commit_callbacks: Any,
    mailoutbox: list[EmailMultiAlternatives],
) -> None:
    organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    EventFactory.create(club=club, organizer=organizer)
    ClubInviteFactory.create(club=club)
    admin = _club_admin(club)
    client = Client()
    client.force_login(admin)
    base = f"/api/v1/clubs/{club.public_code}"

    def answers() -> list[tuple[int, str]]:
        reads = [
            client.get(path)
            for path in (
                "/api/v1/clubs",
                base,
                f"{base}/events",
                f"{base}/admins",
                f"{base}/organizer-grants",
                f"{base}/application-grants",
                "/api/v1/me/notifications",
            )
        ]
        # An update that changes nothing, so it can run twice.
        reads.append(client.patch(base, "{}", content_type="application/json"))
        return [(read.status_code, read.content.decode()) for read in reads]

    before = answers()
    assert {status for status, _ in before} == {200}

    with django_capture_on_commit_callbacks(execute=True):
        report_club(club.pk, actor=_reporter(), reason=ClubReportReason.DUPLICATE)

    assert answers() == before
    assert not any("report" in text.lower() for _, text in before)
    assert not mailoutbox
    assert not QueuedEmail.objects.exists()
    exported = build_export(admin).model_dump(mode="json")
    assert exported["club_reports"] == []


# Account deletion and the data export


def test_deleting_the_reporter_closes_and_deletes_their_reports(club: Club) -> None:
    account = _reporter()
    report_club(club.pk, actor=account, reason=ClubReportReason.OTHER)
    ClubReportFactory.create(
        club=ClubFactory.create(), reporter=account, closed_at="2026-06-01T00:00:00Z"
    )
    other = ClubReportFactory.create(club=club)

    delete_account(account, actor=account)

    assert list(ClubReport.objects.all()) == [other]
    (event,) = _events(AuditAction.CLUB_REPORT_CLOSE)
    assert event.actor_user_id is None
    assert event.after is not None
    assert event.after["rule"] == "reporter_deleted"


def test_the_export_lists_the_reporters_own_reports(club: Club) -> None:
    account = _reporter()
    report = report_club(club.pk, actor=account, reason=ClubReportReason.OTHER)
    ClubReportFactory.create(club=club)
    closer = moderator()
    close_club_report(report, actor=closer, reason=REASON)

    exported = build_export(account).model_dump(mode="json")

    (entry,) = exported["club_reports"]
    assert set(entry) == {"club", "reason", "created_at", "closed_at"}
    assert (entry["club"], entry["reason"]) == (club.public_code, "other")
    assert entry["closed_at"] is not None
    assert REASON not in json.dumps(exported)
    assert closer.email not in json.dumps(exported)
