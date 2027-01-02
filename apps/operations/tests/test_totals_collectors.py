"""The samples behind the Totals tab (#815, ADR 0165: OD3, OD4, OD6, OD7, OD8,
OD21). Made-up data only."""

import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club, Organizer
from apps.clubs.tests.factories import ClubFactory, OrganizerFactory, closed_organizer
from apps.events.tests.factories import EventFactory
from apps.exports.models import DataExport, ExportStatus
from apps.operations import registry, totals_tab
from apps.operations.collectors import TOTALS
from apps.operations.models import DailySample
from apps.operations.registry import (
    ALL_STAFF,
    SUPERUSERS,
    Cadence,
    Collector,
    Combine,
    Unit,
)
from apps.operations.services import take_samples
from apps.operations.tests.registering import restored_registry
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.assistant_flow import AccessToken, stored_code, stored_tokens
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    assistant_application,
)
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import PictureDeletion, Player
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player
from apps.webhooks.models import WebhookEndpoint
from apps.webhooks.tests.factories import WebhookEndpointFactory

pytestmark = pytest.mark.django_db

# A Wednesday. Its week began on the 28th, and the one before on the 21st.
NOW = datetime(2026, 12, 30, 12, 3, tzinfo=UTC)
WEEK = datetime(2026, 12, 28, tzinfo=UTC)
LAST_WEEK = datetime(2026, 12, 21, tzinfo=UTC)
DAY = timedelta(days=1)
MOMENT = timedelta(microseconds=1)
SECRET = "made-up secret detail"

VIEW_ACCOUNTS = "accounts.view_user"
VIEW_APPS = "partners.view_partnerapplication"
VIEW_PLAYERS = "players.view_player"
ORGANIZER_STATES = ("verified", "in_trial", "unverified", "closed")
OFFICIAL = ("singles", "doubles")
APP_STATES = ("not_requested", "requested", "approved", "suspended", "revoked")

# The whole list of what the tab may store: the cadence, how it combines, who
# may see it, and its labels. Read OD3 to OD8 before you change it.
ALLOWED = {
    "accounts_total": (Cadence.WEEK, Combine.LAST, VIEW_ACCOUNTS, ("",)),
    "new_accounts": (Cadence.WEEK, Combine.TOTAL, VIEW_ACCOUNTS, ("",)),
    "account_deletions": (Cadence.WEEK, Combine.TOTAL, VIEW_ACCOUNTS, ("",)),
    "linked_apps_total": (Cadence.WEEK, Combine.LAST, VIEW_APPS, ("",)),
    "profile_pictures_total": (Cadence.WEEK, Combine.LAST, VIEW_PLAYERS, ("",)),
    "organizers_total": (
        Cadence.DAY,
        Combine.LAST,
        "clubs.view_organizer",
        ORGANIZER_STATES,
    ),
    "clubs_total": (Cadence.DAY, Combine.LAST, "clubs.view_club", ("",)),
    "events_total": (Cadence.DAY, Combine.LAST, "events.view_event", ("",)),
    "partner_apps_total": (Cadence.WEEK, Combine.LAST, VIEW_APPS, APP_STATES),
    "webhook_endpoints_total": (
        Cadence.DAY,
        Combine.LAST,
        "webhooks.view_webhookendpoint",
        ("",),
    ),
    "pictures_to_delete": (Cadence.WEEK, Combine.LAST, VIEW_PLAYERS, ("",)),
    "data_exports_waiting": (Cadence.HOUR, Combine.HIGHEST, VIEW_ACCOUNTS, ("",)),
    "oldest_data_export_age": (Cadence.HOUR, Combine.HIGHEST, VIEW_ACCOUNTS, ("",)),
}

# Metrics of the Ratings tab (#812) that this tab shows too, and stores nothing
# for. A deletion lowers the first, so it is weekly.
REUSED = {
    "players_total": (Cadence.WEEK, Combine.LAST, VIEW_PLAYERS, ("",)),
    "provisional_ratings": (Cadence.DAY, Combine.LAST, ALL_STAFF, OFFICIAL),
    "settled_ratings": (Cadence.DAY, Combine.LAST, VIEW_PLAYERS, OFFICIAL),
}


def _collector(name: str) -> Collector:
    [found] = [
        one for one in registry.collectors() if name in {m.name for m in one.metrics}
    ]
    return found


def _read(name: str, now: datetime = NOW) -> dict[str, float]:
    """The readings of one metric, by label."""
    readings = list(_collector(name).read(now))
    return {one.label: one.value for one in readings if one.metric == name}


def _one(name: str, now: datetime = NOW) -> float:
    found = _read(name, now)
    assert set(found) == {""}
    return found[""]


def _joined(at: datetime) -> User:
    account: User = UserFactory.create()
    User.objects.filter(pk=account.pk).update(date_joined=at)
    account.refresh_from_db()
    return account


def _event(action: AuditAction, at: datetime) -> None:
    # The rows are append-only, so the time goes in with the row.
    AuditEvent.objects.create(
        created_at=at,
        action=action,
        target_content_type=ContentType.objects.get_for_model(User),
        target_object_id="1",
        reason=SECRET,
    )


@pytest.fixture
def only_ours() -> Iterator[None]:
    """No other collector runs."""
    kept = [
        one
        for one in registry.collectors()
        if {metric.name for metric in one.metrics} & set(ALLOWED)
    ]
    with restored_registry(empty=True):
        registry._collectors.extend(kept)
        yield


# What may be stored


def test_od8_each_total_has_its_cadence_and_its_permission() -> None:
    found = {
        metric.name: (metric.cadence, metric.combine, metric.seen_by, metric.labels)
        for metric in TOTALS
    }

    assert found == ALLOWED
    assert not any(metric.finished or metric.ranking for metric in TOTALS)
    units = {metric.name: metric.unit for metric in TOTALS}
    assert units.pop("oldest_data_export_age") is Unit.SECONDS
    assert set(units.values()) == {Unit.COUNT}
    assert SUPERUSERS not in {metric.seen_by for metric in TOTALS}


def test_od8_the_tab_draws_these_series_and_no_others() -> None:
    drawn = {name for chart in totals_tab.CHARTS for name in chart.metrics}
    found = {
        metric.name: (metric.cadence, metric.combine, metric.seen_by, metric.labels)
        for metric in map(registry.get_metric, drawn)
    }

    assert found == ALLOWED | REUSED


# Accounts


def test_accounts_leave_out_the_kept_rows_of_deleted_ones() -> None:
    before = _one("accounts_total")
    kept, gone, inactive = UserFactory.create_batch(3)
    PartnerApplicationFactory.create(user=kept)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    assert _one("accounts_total") == before + 3

    assert delete_account(kept, actor=kept).account_kept
    assert not delete_account(gone, actor=gone).account_kept

    # Staff deactivated the third. It is still an Account.
    assert User.objects.filter(pk=kept.pk).exists()
    assert _one("accounts_total") == before + 1


def test_new_accounts_are_those_of_the_whole_week_before() -> None:
    for at in (LAST_WEEK, WEEK - MOMENT):
        _joined(at)
    for at in (LAST_WEEK - MOMENT, WEEK, NOW):
        _joined(at)

    assert _one("new_accounts") == 2
    # Later in the week, and on another try, the same week is counted.
    assert _one("new_accounts", WEEK) == 2
    assert _one("new_accounts", WEEK + 7 * DAY - MOMENT) == 2
    # The next week has the other two.
    assert _one("new_accounts", WEEK + 7 * DAY) == 2


def test_deletions_are_those_of_the_whole_week_before() -> None:
    for at in (LAST_WEEK, WEEK - MOMENT, LAST_WEEK - MOMENT, WEEK, NOW):
        _event(AuditAction.ACCOUNT_DELETE, at)
    _event(AuditAction.SESSION_END, LAST_WEEK)

    assert _one("account_deletions") == 2
    assert _one("account_deletions", WEEK) == 2
    assert _one("account_deletions", WEEK + 7 * DAY - MOMENT) == 2
    assert _one("account_deletions", WEEK + 7 * DAY) == 2


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        Permission.objects.get(codename="remove_underage_player")
    )
    return User.objects.get(pk=account.pk)


def _this_week() -> tuple[datetime, datetime]:
    """The start of the real week and of the next one. An Audit Event gets the
    real time, so what happens now is in the row of the next week."""
    start = registry.floor(timezone.now(), Cadence.WEEK.value)
    return start, start + Cadence.WEEK.value


def test_od6_the_removals_of_children_cannot_be_worked_out() -> None:
    """The Accounts before, with those that joined and without those deleted, are
    the Accounts now. A rest would be the number of removals (OD7)."""
    start, following = _this_week()
    moderator = _moderator()
    child, leaver, keeper = PlayerFactory.create_batch(3)
    PartnerApplicationFactory.create(user=keeper.account)
    User.objects.update(date_joined=start - DAY)
    before = _one("accounts_total", start)
    _joined(start)

    remove_underage_player(child, moderator=moderator)
    for player in (leaver, keeper):
        delete_account(player.account, actor=player.account)

    assert _one("account_deletions", following) == 3
    assert _one("new_accounts", following) == 1
    after = before + _one("new_accounts", following) - 3
    assert after == _one("accounts_total", following)


def test_od6_the_deletions_are_one_number_with_no_label() -> None:
    _event(AuditAction.ACCOUNT_DELETE, LAST_WEEK)
    _event(AuditAction.PLAYER_UNDERAGE_REMOVE, LAST_WEEK)

    assert _read("account_deletions") == {"": 2}


@pytest.mark.parametrize("kept", [True, False])
def test_who_joined_and_left_in_one_week_is_only_in_the_deletions(kept: bool) -> None:
    start, following = _this_week()
    account = _joined(start)
    if kept:
        PartnerApplicationFactory.create(user=account)

    assert delete_account(account, actor=account).account_kept is kept

    assert _one("new_accounts", following) == 0
    assert _one("account_deletions", following) == 1


# Linked apps and pictures


def test_linked_apps_are_pairs_of_an_account_and_an_app() -> None:
    first, second = PartnerApplicationFactory.create_batch(2)
    player, other = PlayerFactory.create_batch(2)

    def consent(who: Player, app: PartnerApplication) -> None:
        LinkConsent.objects.create(
            account=who.account,
            application=app,
            scope="ratings:read",
            first_granted_at=NOW,
            granted_at=NOW,
        )

    def link(who: Player, app: PartnerApplication, source: LinkSource) -> None:
        organizer = (
            None if source is LinkSource.OAUTH_LINKED else OrganizerFactory.create()
        )
        PlatformPlayerLink.objects.create(
            application=app,
            platform_player_id=f"made-up-{who.pk}",
            player=who,
            source=source,
            organizer=organizer,
            confirmed_by=who.account,
            confirmed_at=NOW,
        )

    assert _one("linked_apps_total") == 0
    # The same pair in both tables is one linked app.
    consent(player, first)
    link(player, first, LinkSource.OAUTH_LINKED)
    # Each of these is one more.
    consent(player, second)
    link(other, first, LinkSource.OAUTH_LINKED)
    # An Organizer made this one, so the player linked nothing.
    link(other, second, LinkSource.ORGANIZER_CONFIRMED)

    with CaptureQueriesContext(connection) as queries:
        assert _one("linked_apps_total") == 3
    assert len(queries) == 1


def test_an_assistant_is_a_linked_app_while_it_holds_a_live_token_or_code() -> None:
    application = assistant_application()
    connected, ended, asked = UserFactory.create_batch(3)
    for account in (connected, ended, asked):
        LinkConsent.objects.create(
            account=account,
            application=application,
            scope="players:read",
            first_granted_at=NOW,
            granted_at=NOW,
        )
    assert _one("linked_apps_total") == 0

    # Two connections of one Account are one linked app.
    for _ in range(2):
        stored_tokens(application, account=connected)
    stored_code(application, account=connected)
    stored_code(application, account=asked)
    now = timezone.now()
    # Its connection ended, so its refresh token is no longer live.
    stored_tokens(application, account=ended, allowed_at=now - 91 * DAY)
    AccessToken.objects.filter(user=ended).update(expires=now - DAY)

    assert _one("linked_apps_total", now) == 2
    # Two hours on, the code is over and the other connection goes on.
    assert _one("linked_apps_total", now + timedelta(hours=2)) == 1


def test_pictures_that_are_stored_and_that_wait_to_be_deleted() -> None:
    for number, player in enumerate(PlayerFactory.create_batch(3)):
        if number:
            Player.objects.filter(pk=player.pk).update(picture_key=f"{number:032}")
    PictureDeletion.objects.create(key="a" * 32)

    assert _one("profile_pictures_total") == 2
    assert _one("pictures_to_delete") == 1


# Records of Organizers and partners


def test_each_organizer_is_in_one_state() -> None:
    moderator = UserFactory.create()
    OrganizerFactory.create_batch(4)
    trial, *verified = OrganizerFactory.create_batch(3)
    Organizer.objects.filter(pk__in=[one.pk for one in (trial, *verified)]).update(
        verified_at=NOW, verified_by=moderator
    )
    Organizer.objects.filter(pk__in=[one.pk for one in verified]).update(
        trial_ended_at=NOW
    )
    closed_organizer()

    found = _read("organizers_total")

    assert found == {"verified": 2, "in_trial": 1, "unverified": 4, "closed": 1}
    assert sum(found.values()) == Organizer.objects.count()
    assert found["in_trial"] == sum(one.in_trial for one in Organizer.objects.all())


def test_each_partner_app_is_in_one_state() -> None:
    PartnerApplicationFactory.create_batch(2)
    requested, revoked = PartnerApplicationFactory.create_batch(2)
    approved, asks_again, suspended = map(
        approve, PartnerApplicationFactory.create_batch(3)
    )

    def write(app: PartnerApplication, **values: datetime) -> None:
        PartnerApplication.objects.filter(pk=app.pk).update(**values)

    write(requested, production_requested_at=NOW)
    write(revoked, revoked_at=NOW)
    write(asks_again, production_requested_at=NOW)
    write(suspended, suspended_at=NOW)

    found = _read("partner_apps_total")

    assert found == {
        "not_requested": 2,
        "requested": 1,
        "approved": 2,
        "suspended": 1,
        "revoked": 1,
    }
    assert sum(found.values()) == PartnerApplication.objects.count()
    assert approved.is_approved


def test_od21_a_state_without_a_record_is_zero() -> None:
    assert _read("organizers_total") == dict.fromkeys(ORGANIZER_STATES, 0)
    assert _read("partner_apps_total") == dict.fromkeys(APP_STATES, 0)


def test_clubs_events_and_webhook_endpoints() -> None:
    ClubFactory.create_batch(2)
    EventFactory.create()
    WebhookEndpointFactory.create_batch(3)

    assert _one("clubs_total") == Club.objects.count() >= 2
    assert _one("events_total") == 1
    assert _one("webhook_endpoints_total") == WebhookEndpoint.objects.count() == 3


# Data exports


def test_the_data_exports_that_wait() -> None:
    assert _one("data_exports_waiting") == 0
    assert _one("oldest_data_export_age") == 0
    for minutes in (5, 90):
        DataExport.objects.create(
            account=UserFactory.create(),
            requested_at=NOW - timedelta(minutes=minutes),
        )
    DataExport.objects.create(
        account=UserFactory.create(),
        status=ExportStatus.READY,
        content="{}",
        key_hash="0" * 64,
        requested_at=NOW - DAY,
        built_at=NOW,
        expires_at=NOW + DAY,
    )

    assert _one("data_exports_waiting") == 2
    assert _one("oldest_data_export_age") == 90 * 60
    # A clock that is a little behind gives no negative age.
    assert _one("oldest_data_export_age", NOW - DAY) == 0


# The collectors


def test_od4_od6_the_collectors_read_nothing_about_a_person() -> None:
    names = {_collector(name).metrics[0].name for name in ALLOWED}

    with CaptureQueriesContext(connection) as queries:
        for name in names:
            _read(name)

    # One plain count for each, and no more.
    assert len(queries) == len(names)
    for query in queries:
        sql = query["sql"].lower()
        assert "count(*)" in sql, sql
        for word in ("last_login", "session", "birth", "gender", "city", "region"):
            assert word not in sql, sql


def test_od7_only_the_action_and_the_time_of_an_audit_event_are_read() -> None:
    with CaptureQueriesContext(connection) as queries:
        _read("account_deletions")

    [query] = queries
    named = {
        field.column
        for field in AuditEvent._meta.concrete_fields
        if f'"{field.column}"' in query["sql"]
    }
    assert named == {"action", "created_at"}


@pytest.mark.usefixtures("only_ours")
def test_od16_the_weekly_totals_are_stored_once_at_the_start_of_the_week() -> None:
    _joined(LAST_WEEK)

    take_samples(NOW)
    _joined(LAST_WEEK)
    take_samples(NOW + DAY)

    weekly = {n for n, (cadence, *_) in ALLOWED.items() if cadence is Cadence.WEEK}
    rows = DailySample.objects.filter(metric__in=weekly)
    assert set(rows.values_list("metric", "day")) == {
        (name, date(2026, 12, 28)) for name in weekly
    }
    new = rows.get(metric="new_accounts")
    assert (new.last, new.total) == (1, 1)
    # Two days have a row of each daily total.
    assert DailySample.objects.filter(metric="clubs_total").count() == 2


@pytest.mark.usefixtures("only_ours")
def test_od17_a_total_that_fails_hides_only_itself(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*args: object, **options: object) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(Club.objects, "count", fail)
    with caplog.at_level(logging.WARNING):
        take_samples(NOW)

    stored = set(DailySample.objects.values_list("metric", flat=True))
    expected = {n for n, (cadence, *_) in ALLOWED.items() if cadence.daily}
    assert expected - stored == {"clubs_total"}
    assert SECRET not in caplog.text
