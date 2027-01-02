"""Made-up records and the checks that the Operations dashboard shows none
of them (#818, ADR 0165).

``test_dashboard_privacy.py`` runs the checks on the real dashboard, and then
with one rule broken at a time, when they must report it. Each check returns
its problems as text, so an empty list means that it passed.

What the checks do not cover:

- A judge that counts guarded records without asking ``view.may_see``. Its
  sentence is a plain number. ``test_tabs.py`` tests the judges.
- The rest of OPEN while it answers a request. ``run_marked_requests`` fills
  the counters of the web (#808) through their own middleware only.
  ``run_marked_tasks`` fills those of the worker (#807), ``run_marked_calls``
  those of the outside services (#820), ``run_marked_deliveries`` those of the
  emails and pushes (#811), ``run_marked_refusals`` those of what OPEN refused
  (#816), ``run_marked_exchange`` that of the MCP server (#945), and
  ``recorded_cache`` sees them all.
"""

import hashlib
import ipaddress
import itertools
import json
import logging
import pickletools
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import pytest
import requests
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from anymail.exceptions import AnymailRecipientsRefused
from botocore.exceptions import ClientError
from celery.exceptions import Retry, WorkerLostError
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.apps import apps
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.db import connection, models
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.text import slugify

from apps.accounts import breached
from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.accounts.tests.headless import PASSWORD
from apps.accounts.tests.passkey_flows import verified_account
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.clubs.models import (
    Club,
    Organizer,
    OrganizerReport,
    OrganizerReportReason,
    OrganizerRereview,
    OrganizerVerificationQuestion,
    RereviewTrigger,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubPictureReportFactory,
    ClubReportFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerInviteFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.emails.models import QueuedEmail
from apps.emails.tasks import send_queued_email, sweep_queued_emails
from apps.emails.tests import backends
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.exports.models import DataExport
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    ConfirmationDecision,
    FlagReason,
    FlagRule,
    Match,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchVouch,
    NoticeDigestEntry,
    NoticeKind,
    RatingFormat,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
    Team,
    VoidDispute,
)
from apps.notifications import push
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind, PushSubscription
from apps.notifications.vapid import b64url
from apps.operations import registry, services
from apps.operations.dashboard import Fact, Section, Tab
from apps.operations.models import DailySample, Sample
from apps.operations.registry import ALL_STAFF, SUPERUSERS
from apps.operations.review_queues import QUEUES
from apps.operations.services import TimeRange
from apps.operations.tests.reviewed_dashboard import ReviewedMetric
from apps.operations.thresholds import LEAST_CLOSED
from apps.outbound_http import client
from apps.partners.models import (
    ApplicationReview,
    ClubApplicationGrant,
    LinkConsent,
    LinkRequest,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.tests.exchange_flow import exchange
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)
from apps.partners.token_exchange import rotate_secret
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players import pictures
from apps.players.models import (
    ClubMembership,
    GenderDivision,
    PictureDeletion,
    PictureReport,
    PictureReportReason,
    Player,
    SignupHold,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, normalize
from apps.public_ids.models import IssuedCode
from apps.ratings import services as rating_services
from apps.ratings.engine_adapter import live_config
from apps.ratings.models import (
    EngineSnapshot,
    LiveUpdateRefusal,
    RatingNotice,
    RatingPercentile,
    RatingReplayRequest,
    ReplayReason,
)
from apps.ratings.services import replay_ratings
from apps.ratings.tasks import update_ratings_for_match
from apps.ratings.tests.builders import PLAYED_ON, saved_match
from apps.ratings.tests.factories import make_state
from apps.webhooks.models import WebhookEventStatus, WebhookEventType
from apps.webhooks.tests.factories import (
    WebhookDeliveryFactory,
    WebhookEndpointFactory,
    WebhookEventFactory,
)
from config import (
    data_stores,
    delivery_counts,
    operations,
    request_counters,
    security_counts,
    service_calls,
    status_page_alert,
    task_counters,
)
from config.celery import HEARTBEAT_CACHE_KEY, ping
from config.logging import JsonFormatter
from config.tests.counted_tasks import (
    child_process,
    made_up_counted_task,
    main_process,
    report_lost,
)
from config.tests.counted_tasks import run as run_task
from config.tests.counter_store import CounterStore
from config.tests.valkey_info import VALKEY_INFO

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# As it is before ``recorded_cache`` replaces it.
_cache_set = LocMemCache._set  # type: ignore[attr-defined]

# In every text of the made-up records. No real text holds it.
MARK: Final = "zqmark"
IP_ADDRESSES: Final = ("203.0.113.77", "2001:db8::77")
BIRTH_YEAR: Final = 1937
# Each new row id is this or a little more, so an id is easy to find.
FIRST_ROW_ID: Final = 1_918_270_001

FRAGMENT: Final = {"HX-Request": "true"}
REFRESH: Final = {**FRAGMENT, "X-Operations-Refresh": "true"}


# The made-up records


def start_row_ids_high() -> None:
    """Postgres undoes this with the test's transaction."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT quote_ident(sequencename) FROM pg_sequences"
            " WHERE schemaname = current_schema() AND max_value > %s",
            [FIRST_ROW_ID],
        )
        for (sequence,) in cursor.fetchall():
            cursor.execute(f"ALTER SEQUENCE {sequence} RESTART WITH {FIRST_ROW_ID}")


def _player(number: int, division: str, **values: Any) -> Player:
    player: Player = PlayerFactory.create(
        account=UserFactory.create(email=f"{MARK}.player{number}@example.com"),
        first_name=f"{MARK}first",
        last_name=f"{MARK}last",
        birth_year=BIRTH_YEAR,
        gender_division=division,
        city=f"{MARK} city",
        region=f"{MARK} region",
        **values,
    )
    return player


def make_marked_records() -> None:
    """A record of each kind that holds personal data or text someone typed.

    Left out: OAuth tokens and allauth's keys and tokens, which hold secrets
    and row ids only; TOTP and recovery code rows, which are encrypted
    secrets; password hashes and signing secrets; stored sessions, which are
    encoded, so a search of the text would not see a mark in one; and
    ``SocialAccount.extra_data``, which OPEN always stores empty.
    """
    start_row_ids_high()
    club = ClubFactory.create(
        name=f"{MARK} club", city=f"{MARK} city", region=f"{MARK} region"
    )
    Club.objects.filter(pk=club.pk).update(picture_key=MARK, picture_version=MARK)
    organizer = OrganizerFactory.create(name=f"{MARK} organizer")
    event = EventFactory.create(
        name=f"{MARK} event",
        organizer=organizer,
        club=club,
        kind=EventKind.TOURNAMENT,
    )
    mens, womens = GenderDivision.MENS, GenderDivision.WOMENS
    men = [_player(number, mens) for number in range(4)]
    women = [_player(number, womens) for number in range(4, 8)]
    player = men[0]
    Player.objects.filter(pk=player.pk).update(
        home_club=club, picture_key=MARK, picture_version=MARK
    )
    ClubMembership.objects.create(player=player, club=club)
    account = player.account
    assert account is not None
    EmailAddress.objects.create(user=account, email=account.email, verified=True)
    SocialAccount.objects.create(
        user=account,
        provider="google",
        uid=f"{MARK}-uid",
    )
    for number, address in enumerate(IP_ADDRESSES):
        UserSession.objects.create(
            user=account,
            ip=address,
            session_key=f"{MARK}{number}",
            user_agent=f"{MARK} browser",
            data={"device": MARK},
        )
    DataExport.objects.create(account=account, content=f"{MARK} export")

    application = approved_application(
        name=f"{MARK} app",
        client_id=f"{MARK}-client",
        user=account,
        purpose=f"{MARK} purpose",
        security_contact_email=f"{MARK}.security@example.com",
        redirect_uris=f"https://{MARK}.example.com/callback",
        post_logout_redirect_uris=f"https://{MARK}.example.com/signed-out",
        allowed_origins=f"https://{MARK}.example.com",
        card_origins=f"https://{MARK}.example.com",
    )
    PlatformPlayerLink.objects.create(
        application=application,
        platform_player_id=f"{MARK}-player",
        player=player,
        source=LinkSource.OAUTH_LINKED,
        confirmed_by=account,
        confirmed_at=timezone.now(),
    )

    # Rated matches of each rating format, then one that waits for a rating,
    # one that a flag holds, and one that is disputed.
    for number, teams in enumerate((men, women, [men[0], women[0], men[1], women[1]])):
        saved_match(
            players={Team.A: teams[:2], Team.B: teams[2:]},
            event=event,
            external_id=f"{MARK}-doubles-{number}",
            location=f"{MARK} location",
            event_label=f"{MARK} event label",
            bracket_label=f"{MARK} bracket",
            submitted_by_user=None,
            submitted_by_application=application,
        )
    singles = {Team.A: men[:1], Team.B: men[1:2]}
    saved_match(match_format=MatchFormat.SINGLES, players=singles, event=event)
    RatingReplayRequest.objects.create(
        earliest_date=PLAYED_ON, reason=ReplayReason.SCHEDULED
    )
    replay_ratings()
    saved_match(match_format=MatchFormat.SINGLES, players=singles, event=event)
    held, _ = saved_match(
        match_format=MatchFormat.SINGLES, players=singles, event=event
    )
    disputed, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players=singles,
        event=event,
        status=MatchStatus.DISPUTED,
    )
    newcomer = _player(8, womens)
    for rating_format in RatingFormat.values:
        # Under the loaded parameters, or the unrated matches get no count.
        make_state(
            newcomer,
            rating_format=rating_format,
            parameter_fingerprint=live_config().parameter_fingerprint,
        )

    request = verification_request(
        organizer,
        clubs=[club],
        statement=f"{MARK} statement",
        website=f"https://{MARK}.example.com",
        event_links=[f"https://{MARK}.example.com/event"],
        platform_name=f"{MARK} platform",
        note=f"{MARK} note",
        listing_results=[{"redirect_host": f"{MARK}.example.com"}],
    )
    question = OrganizerVerificationQuestion.objects.create(
        request=request, note=f"{MARK} question"
    )
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        asked_at=timezone.now() - timedelta(days=365)
    )
    OrganizerRereview.objects.create(
        organizer=organizer, trigger=RereviewTrigger.ADMIN_ADDED
    )
    OrganizerReport.objects.create(
        organizer=organizer, reporter=account, reason=OrganizerReportReason.OTHER
    )
    ApplicationReview.objects.create(application=application, flag_count=3)

    endpoint = WebhookEndpointFactory.create(
        application=application, url=f"https://{MARK}.example.com/hook"
    )
    WebhookDeliveryFactory.create(
        webhook_event=WebhookEventFactory.create(
            endpoint=endpoint,
            event_type=WebhookEventType.MATCH_CONFIRMED,
            match=disputed,
            payload={"match": str(disputed.public_code), "name": MARK},
        )
    )
    _make_webhook_trouble(application, disputed)
    QueuedEmail.objects.create(
        template="account/email/made_up",
        from_email="noreply@example.com",
        to=account.email,
        subject=f"{MARK} subject",
        body=f"{MARK} body",
        html=f"<p>{MARK}</p>",
    )
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now())
    _make_account_records(player, account, application)
    _make_club_records(club, organizer, account, application)
    _make_match_records(held, disputed, player, account)
    _make_closed_items()
    _make_old_events(player, account)
    _make_joined_and_deleted(player)


def _make_webhook_trouble(application: PartnerApplication, match: Match) -> None:
    """In the last whole hour, a try with an answer and an event that was lost, at
    an endpoint of each state (#811)."""
    now = timezone.now()
    before = registry.floor(now, timedelta(hours=1)) - timedelta(minutes=30)
    for state in (
        {"failing_since": before},
        {"failing_since": before, "resting_until": now + timedelta(hours=1)},
        {"disabled_at": before, "disabled_by_open": True},
    ):
        endpoint = WebhookEndpointFactory.create(
            application=application, url=f"https://{MARK}.example.com/hook", **state
        )
        WebhookDeliveryFactory.create(
            webhook_event=WebhookEventFactory.create(
                endpoint=endpoint,
                match=match,
                payload={"name": MARK},
                status=WebhookEventStatus.FAILED,
                next_attempt_at=None,
                finished_at=before,
            ),
            attempt=2,
            started_at=before,
            duration_ms=700,
            status_code=503,
        )


def _make_closed_items() -> None:
    """Closed copies of the marked item in each review queue, enough for a
    median."""
    now = timezone.now()
    for queue in QUEUES:
        manager = apps.get_model(queue.model)._default_manager
        item = manager.get()
        extra = {"close_rule": "moderator"} if queue.slug == "app_reviews" else {}
        for hours in range(LEAST_CLOSED):
            item.pk = None
            item._state.adding = True
            for name, value in {queue.closed: now, **extra}.items():
                setattr(item, name, value)
            item.save()
            times = {
                queue.opened: now - timedelta(days=5, hours=hours),
                queue.closed: now - timedelta(days=3),
            }
            manager.filter(pk=item.pk).update(**times)


def _make_old_events(player: Player, account: "_User") -> None:
    """An event of every action, on a day that has ended and is counted."""
    AuditEvent.objects.bulk_create(
        AuditEvent(
            created_at=timezone.now() - timedelta(days=days),
            action=action,
            actor_user=account,
            target_content_type=ContentType.objects.get_for_model(Player),
            target_object_id=str(player.pk),
            before={"note": MARK},
            after={"note": MARK},
            reason=f"{MARK} reason",
        )
        for days in (2, 3)
        for action in AuditAction
    )


def _make_joined_and_deleted(player: Player) -> None:
    """An Account that joined in the week before, a deleted one whose row stays,
    and the events of both kinds of deletion in that week (#815)."""
    week_ago = timezone.now() - timedelta(days=7)
    joined = UserFactory.create(email=f"{MARK}.joined@example.com")
    type(joined).objects.filter(pk=joined.pk).update(date_joined=week_ago)
    deleted = UserFactory.create(email=f"{MARK}.deleted@example.com")
    PartnerApplicationFactory.create(user=deleted, name=f"{MARK} kept app")
    assert delete_account(deleted, actor=deleted).account_kept
    AuditEvent.objects.bulk_create(
        AuditEvent(
            created_at=week_ago,
            action=action,
            target_content_type=ContentType.objects.get_for_model(Player),
            target_object_id=str(player.pk),
            reason=f"{MARK} reason",
        )
        for action in (AuditAction.ACCOUNT_DELETE, AuditAction.PLAYER_UNDERAGE_REMOVE)
    )


def _make_account_records(
    player: Player, account: "_User", application: PartnerApplication
) -> None:
    now = timezone.now()
    SignupHold.objects.create(
        account=UserFactory.create(email=f"{MARK}.signup@example.com"),
        first_name=f"{MARK}first",
        last_name=f"{MARK}last",
        birth_year=BIRTH_YEAR,
        birth_month=5,
        gender_division=GenderDivision.WOMENS,
        city=f"{MARK} city",
        region=f"{MARK} region",
        password_marker=MARK,
    )
    Authenticator.objects.create(
        user=account,
        type=Authenticator.Type.WEBAUTHN,
        data={"name": f"{MARK} passkey", "credential": {}},
    )
    PictureReport.objects.create(
        player=player,
        reporter=account,
        reason=PictureReportReason.OTHER,
        picture_version=MARK,
    )
    PictureDeletion.objects.create(key=MARK)
    PushSubscription.objects.create(
        account=account,
        endpoint=f"https://{MARK}.example.com/push",
        endpoint_hash=MARK,
        p256dh=f"{MARK}-key",
        auth=f"{MARK}-auth",
    )
    RatingPercentile.objects.create(
        player=player, rating_format=RatingFormat.SINGLES, percentile=50
    )
    # The match above stored one already when it changed the player's rating.
    RatingNotice.objects.update_or_create(
        player=player, defaults={"waiting_since": now}
    )
    LinkConsent.objects.create(
        account=account,
        application=application,
        scope="ratings:read",
        first_granted_at=now,
        granted_at=now,
    )
    LinkRequest.objects.create(
        handle_hash=MARK,
        account=account,
        application=application,
        redirect_uri=f"https://{MARK}.example.com/callback",
        scope="ratings:read",
        state=f"{MARK}-state",
        code_challenge=MARK,
        expires_at=now + timedelta(minutes=10),
    )
    WebhookEventFactory.create(
        endpoint=WebhookEndpointFactory.create(application=application),
        event_type=WebhookEventType.RATING_UPDATED,
        player=player,
        match=None,
    )
    LogEntry.objects.create(
        user=account,
        content_type=ContentType.objects.get_for_model(Player),
        object_id=str(player.pk),
        object_repr=f"{MARK} player",
        action_flag=CHANGE,
        change_message=f"{MARK} message",
    )
    record_event(
        action=AuditAction.ADMIN_CHANGE,
        target=player,
        actor=account,
        before={"note": MARK},
        after={"note": MARK},
        reason=f"{MARK} reason",
    )


def _make_club_records(
    club: Club,
    organizer: Organizer,
    account: "_User",
    application: PartnerApplication,
) -> None:
    ClubRoleFactory.create(club=club, account=account)
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    ClubInviteFactory.create(
        club=club, invited_by=account, email=f"{MARK}.club@example.com"
    )
    OrganizerInviteFactory.create(
        organizer=organizer, invited_by=account, email=f"{MARK}.invite@example.com"
    )
    ClubReportFactory.create(club=club, reporter=account)
    ClubPictureReportFactory.create(club=club, reporter=account)
    ClubApplicationGrant.objects.create(club=club, application=application)
    OrganizerApplicationGrant.objects.create(
        organizer=organizer, application=application
    )


def _make_match_records(
    held: Match, disputed: Match, player: Player, account: "_User"
) -> None:
    flag = MatchFlag.objects.create(
        match=held, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=disputed
    )
    MatchVouch.objects.create(flag=flag, match=held, account=account)
    MatchConfirmation.objects.create(
        match=disputed, player=player, decision=ConfirmationDecision.DISPUTE
    )
    VoidDispute.objects.create(match=disputed, player=player)
    # The disputed match, which waits for no rating, so no count changes.
    LiveUpdateRefusal.objects.create(
        snapshot=EngineSnapshot.objects.get(), match=disputed
    )
    Notification.objects.create(
        account=account, kind=NotificationKind.MATCH_HELD, match=held
    )
    NoticeDigestEntry.objects.create(
        account=account, kind=NoticeKind.MATCH_RECORDED, match=held, team=Team.A
    )
    batch = SubmissionBatch.objects.create(
        submitted_by_user=account, event=disputed.event
    )
    ResultsFile.objects.create(
        submission_batch=batch,
        location=f"{MARK} location",
        content=f"name\n{MARK}\n".encode(),
        report=[{"row": 1, "match": str(disputed.public_code)}],
    )
    BulkVoidRun.objects.create(
        scope=BulkVoidScope.ORGANIZER,
        submission_batch=batch,
        requested_by=account,
        reason=f"{MARK} reason",
    )
    _make_finished_match_work(held, player, account)


def _make_finished_match_work(match: Match, player: Player, account: "_User") -> None:
    """What the panels of #813 count besides (all but the open cases above): on a
    day that has ended, a match that both teams confirmed, an unusual flag, and
    results files and bulk voids of each outcome. Of each number at least one is
    not zero."""
    before, day = (timezone.now() - timedelta(days=days) for days in (3, 2))

    def times(row: models.Model, **values: Any) -> None:
        # As a raw write would: a ledger row refuses an update.
        models.QuerySet(model=type(row)).filter(pk=row.pk).update(**values)

    # Voided since, so it waits for no rating.
    confirmed, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [_player(9, GenderDivision.WOMENS)]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        status=MatchStatus.VOIDED,
        location=f"{MARK} location",
    )
    times(confirmed, created_at=before)
    for row in MatchConfirmation.objects.filter(match=confirmed):
        times(row, created_at=day)
    flag = MatchFlag.objects.create(
        match=match,
        reason=FlagReason.UNUSUAL_SUBMISSION,
        rule=FlagRule.LARGE_BATCH,
    )
    times(flag, created_at=day)
    for status, error_code, finished_at in (
        (ResultsFileStatus.DONE, "", day),
        # Not a code of OPEN's.
        (ResultsFileStatus.FAILED, MARK, None),
    ):
        batch = SubmissionBatch.objects.create(
            submitted_by_user=account, event=match.event
        )
        made = ResultsFile.objects.create(
            submission_batch=batch,
            location=f"{MARK} location",
            status=status,
            error_code=error_code,
            processed_at=day,
            report=[
                {
                    "row": 1,
                    "result": "recorded",
                    "match": str(match.public_code),
                    "issues": [{"message": MARK}],
                }
            ],
        )
        times(made, created_at=before)
        BulkVoidRun.objects.create(
            scope=BulkVoidScope.ORGANIZER,
            submission_batch=batch,
            requested_by=account,
            reason=f"{MARK} reason",
            created_at=before,
            finished_at=finished_at,
        )


# CLAUDE.md, "Personal data": each identifying field, but the birth month,
# which no search can tell from another number.
IDENTIFYING_FIELDS: Final = (
    "accounts.User.email",
    "players.Player.display_name",
    "players.Player.first_name",
    "players.Player.last_name",
    "players.Player.birth_year",
    "players.Player.gender_division",
    "players.Player.city",
    "players.Player.region",
    "players.Player.home_club",
    "players.ClubMembership.player",
    "players.ClubMembership.club",
    "players.Player.picture_key",
    "clubs.Organizer.name",
    "clubs.Club.picture_key",
    "platform_links.PlatformPlayerLink.platform_player_id",
    "socialaccount.SocialAccount.uid",
)
# What else the dashboard must never name (OD3).
OTHER_FIELDS: Final = (
    "account.EmailAddress.email",
    "accounts.AgreementAcceptance.account",
    "accounts.User.id",
    "admin.LogEntry.change_message",
    "admin.LogEntry.object_repr",
    "audit.AuditEvent.after",
    "audit.AuditEvent.before",
    "audit.AuditEvent.reason",
    "audit.AuditEvent.target_object_id",
    "clubs.Club.city",
    "clubs.Club.name",
    "clubs.Club.public_code",
    "clubs.Club.region",
    "clubs.ClubInvite.email",
    "clubs.ClubOrganizerGrant.organizer",
    "clubs.ClubPictureReport.reporter",
    "clubs.ClubReport.reporter",
    "clubs.ClubRole.account",
    "clubs.OrganizerInvite.email",
    "clubs.OrganizerMember.account",
    "clubs.OrganizerReport.reporter",
    "clubs.OrganizerVerificationQuestion.note",
    "clubs.OrganizerVerificationRequest.event_links",
    "clubs.OrganizerVerificationRequest.listing_results",
    "clubs.OrganizerVerificationRequest.note",
    "clubs.OrganizerVerificationRequest.platform_name",
    "clubs.OrganizerVerificationRequest.statement",
    "clubs.OrganizerVerificationRequest.website",
    "emails.QueuedEmail.body",
    "emails.QueuedEmail.html",
    "emails.QueuedEmail.subject",
    "emails.QueuedEmail.to",
    "events.Event.name",
    "events.Event.public_code",
    "exports.DataExport.content",
    "matches.BulkVoidRun.reason",
    "matches.Match.bracket_label",
    "matches.Match.event_label",
    "matches.Match.external_id",
    "matches.Match.location",
    "matches.Match.public_code",
    "matches.MatchConfirmation.player",
    "matches.MatchFlag.match",
    "matches.MatchParticipant.player",
    "matches.MatchVouch.account",
    "matches.NoticeDigestEntry.account",
    "matches.ResultsFile.content",
    "matches.ResultsFile.location",
    "matches.ResultsFile.report",
    "matches.SubmissionBatch.submitted_by_user",
    "matches.VoidDispute.player",
    "mfa.Authenticator.data",
    "notifications.Notification.account",
    "notifications.PushSubscription.auth",
    "notifications.PushSubscription.endpoint",
    "notifications.PushSubscription.p256dh",
    "partners.ClubApplicationGrant.club",
    "partners.LinkConsent.account",
    "partners.LinkRequest.redirect_uri",
    "partners.LinkRequest.state",
    "partners.OrganizerApplicationGrant.organizer",
    "partners.PartnerApplication.allowed_origins",
    "partners.PartnerApplication.card_origins",
    "partners.PartnerApplication.client_id",
    "partners.PartnerApplication.name",
    "partners.PartnerApplication.post_logout_redirect_uris",
    "partners.PartnerApplication.purpose",
    "partners.PartnerApplication.redirect_uris",
    "partners.PartnerApplication.security_contact_email",
    "players.PictureDeletion.key",
    "players.PictureReport.reporter",
    "players.Player.public_code",
    "players.PlayerPrivacy.player",
    "players.SignupHold.birth_year",
    "players.SignupHold.city",
    "players.SignupHold.first_name",
    "players.SignupHold.gender_division",
    "players.SignupHold.last_name",
    "players.SignupHold.region",
    "ratings.EngineSnapshot.snapshot",
    "ratings.LiveUpdateRefusal.match",
    "ratings.MatchUpdate.players",
    "ratings.RatingHistory.player",
    "ratings.RatingNotice.player",
    "ratings.RatingPercentile.player",
    "ratings.RatingState.player",
    "usersessions.UserSession.data",
    "usersessions.UserSession.ip",
    "usersessions.UserSession.user_agent",
    "webhooks.WebhookEndpoint.url",
    "webhooks.WebhookEvent.payload",
    "webhooks.WebhookEvent.player",
)


def field_is_marked(path: str) -> bool:
    """Whether a stored value of this field would be found on a page."""
    label, name = path.rsplit(".", 1)
    values = apps.get_model(label)._default_manager.values_list(name, flat=True)
    return any(find_personal_data(_text(value)) for value in values)


# Finding personal data in a text

_EMAIL: Final = re.compile(r"[^\s@\"'<>]+@[^\s@\"'<>]+\.\w+")
_IP_V4: Final = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")
_IP_V6: Final = re.compile(r"(?<![\w:.])[0-9a-f:]*:[0-9a-f:.]*[0-9a-f](?![\w:])", re.I)
_DIVISION: Final = re.compile(
    r"(?<![a-z])(?:wo)?men(?:['\u2019]?s)?(?![a-z])|mixed[ _-]doubles", re.I
)
_CODES: Final = {
    kind: re.compile(
        rf"(?<![a-z0-9]){kind.prefix}(?:-[a-z0-9]{{4}}){{{kind.length // 4}}}"
        r"(?![a-z0-9])",
        re.I,
    )
    for kind in CodeType
}
_ROW_ID: Final = re.compile(rf"(?<!\d)(?<!\d\.){str(FIRST_ROW_ID)[:5]}\d{{5}}(?!\d)")
_BIRTH_YEAR: Final = re.compile(
    rf"(?<![a-z0-9])(?<!\d\.){BIRTH_YEAR}(?![a-z0-9]|\.\d)", re.I
)
_THOUSANDS: Final = re.compile(r"(?<=\d)[,_\u00a0\u202f](?=\d{3}(?!\d))")


def _is_ip_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _hashes() -> set[str]:
    """The start of each usual hash of each address and OPEN Code."""
    texts = {
        *get_user_model()._default_manager.values_list("email", flat=True),
        *IssuedCode.objects.values_list("code", flat=True),
    }
    return {
        hashlib.new(name, text.encode(), usedforsecurity=False).hexdigest()[:16]
        for text in texts
        for name in ("md5", "sha1", "sha256")
    }


def find_personal_data(text: str) -> list[str]:
    """The kinds of personal data in ``text``, each with what was found."""
    text = unescape(text)
    lower = text.lower()
    plain_numbers = _THOUSANDS.sub("", text)
    # An OPEN Code in any case, and with any separator or none.
    compact = re.sub(r"[\W_]", "", text).upper()
    codes = {
        code
        for code in IssuedCode.objects.values_list("code", flat=True)
        if code.replace("-", "") in compact
    }
    for kind, pattern in _CODES.items():
        codes |= {
            found for raw in pattern.findall(text) if (found := normalize(raw, kind))
        }
    addresses = [
        found
        for pattern in (_IP_V4, _IP_V6)
        for found in pattern.findall(text)
        if _is_ip_address(found)
    ]
    # Known ones apart: a colon beside an address, as in a cache key, makes
    # it unclear where an IPv6 address begins and ends.
    addresses += [address for address in IP_ADDRESSES if address in lower]
    kinds: dict[str, Iterable[str]] = {
        "marked text": re.findall(rf"\S*{MARK}\S*", lower),
        "an email address": _EMAIL.findall(text),
        "an OPEN Code": codes,
        "an IP address": addresses,
        "a row id": _ROW_ID.findall(plain_numbers),
        "a birth year": _BIRTH_YEAR.findall(plain_numbers),
        "a gender division": _DIVISION.findall(text),
        "a hash": [start for start in _hashes() if start in lower],
    }
    return [
        f"{kind}: {', '.join(sorted(set(values))[:3])}"
        for kind, values in kinds.items()
        if values
    ]


def _text(value: object) -> str:
    """A whole number without ".0", so that 1937.0 reads as a year."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, bytes):
        return value.decode("latin-1")
    if isinstance(value, dict | list):
        return json.dumps(value)
    return str(value)


# What the dashboard stores, caches, and logs


@contextmanager
def recorded_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The key and the content of each cache write made inside, and each
    write of the counters (OD18), which have a connection of their own.

    Every cache of the tests is a ``LocMemCache``, and ``set`` and ``add``
    both end in ``_set``. Its value is pickled, so the texts and numbers in
    an object are read too, such as the fields of a model instance.
    """
    written: list[str] = []
    store = LocMemCache._set  # type: ignore[attr-defined]

    def record(self: LocMemCache, key: str, value: bytes, *args: Any) -> None:
        parts = [_text(arg) for _, arg, _ in pickletools.genops(value) if arg]
        written.append(" ".join([key, *parts]))
        store(self, key, value, *args)

    count = CounterStore.run

    def record_count(self: CounterStore, command: tuple[Any, ...]) -> Any:
        written.append(" ".join(_text(part) for part in command))
        return count(self, command)

    with monkeypatch.context() as patch:
        patch.setattr(LocMemCache, "_set", record)
        patch.setattr(CounterStore, "run", record_count)
        yield written


def log_text(records: Iterable[logging.LogRecord]) -> str:
    """Each line as it was logged, and as production writes it. The second
    one is scrubbed, so the first one shows more."""
    formatter = JsonFormatter()
    return "\n".join(
        f"{record.getMessage()}\n{formatter.format(record)}" for record in records
    )


def _found(place: str, text: str) -> list[str]:
    return [f"{place} holds {kind}" for kind in find_personal_data(text)]


def check_written(
    cached: Iterable[str], records: Iterable[logging.LogRecord]
) -> list[str]:
    """The cache writes and the log lines. A check that failed was not
    tested, so its log line is a problem of its own."""
    records = list(records)
    failed = [
        f"not tested: {message}"
        for message in dict.fromkeys(record.getMessage() for record in records)
        if re.match(r"Operations (collector|check) .* failed: ", message)
    ]
    return [
        *failed,
        *_found("the cache", "\n".join(cached)),
        *_found("the log", log_text(records)),
    ]


def run_marked_tasks(at: datetime) -> None:
    """Tasks with marked arguments, errors, results, and ids, through the
    real receivers, on a worker with a marked host name.

    The counters then hold a run with each end: one that failed with a
    marked error, one that lost its process, one of a worker that is gone,
    and one that goes on. The made-up task is not one of OPEN's, so it
    counts as ``other``.
    """
    # Celery's own log lines repeat the arguments. They are not a part of
    # the dashboard, and config/logging.py scrubs them.
    with _quiet("celery.app.trace"), pytest.MonkeyPatch.context() as patch:
        patch.setattr(made_up_counted_task, "apply_async", lambda *a, **k: None)
        gone_since = at.timestamp() - 2 * task_counters.GONE_AFTER
        patch.setattr(task_counters, "_time", lambda: gone_since)
        with child_process():
            _run_and_die()
        patch.setattr(task_counters, "_time", at.timestamp)
        with child_process():
            with main_process():
                # It finds the run of the first worker.
                task_counters.main_tick()
            run_task("", task=ping, entry="worker-heartbeat")
            for outcome in ("ok", MARK, "retry"):
                run_task(outcome, entry="worker-heartbeat")
            # A live rating update, which counts how long its match waited.
            patch.setattr(
                rating_services, "update_ratings_for_match", lambda match_id: "updated"
            )
            run_task(
                MARK,
                task=update_ratings_for_match,
                headers={task_counters.QUEUED_AT: at.timestamp() - 20},
            )
            _run_and_die()
            with main_process():
                report_lost(WorkerLostError(MARK))
            run_task(MARK)
            with main_process():
                task_counters.main_stopped()
        with child_process():
            _run_and_die()
            task_counters.main_started()
            task_counters.main_ready(1)
            task_counters.main_tick()


PUSH_ENDPOINT: Final = f"https://fcm.googleapis.com/fcm/send/{MARK}"
PICTURE_KEY: Final = hashlib.md5(MARK.encode(), usedforsecurity=False).hexdigest()


def run_marked_calls(at: datetime) -> None:
    """A call to each outside service that works, and one that fails with a
    marked error, through the code that makes them (#820).

    Only the last step of each, the network, is replaced.
    """
    # Their own log lines name a row, which is not a part of the dashboard.
    with (
        _quiet("celery.app.trace"),
        _quiet("apps.emails.tasks"),
        pytest.MonkeyPatch.context() as patch,
        override_settings(
            EMAIL_BACKEND="anymail.backends.resend.EmailBackend",
            ANYMAIL={"RESEND_API_KEY": MARK},
        ),
    ):
        patch.setattr(service_calls, "is_on", lambda service: True)
        patch.setattr(service_calls, "_time", at.timestamp)
        for fails in (False, True):
            _replace_the_network(patch, fails=fails)
            _call_each_service(at)


def _replace_the_network(patch: pytest.MonkeyPatch, *, fails: bool) -> None:
    email = requests.Response()
    email.status_code = 422 if fails else 200
    email.reason = MARK
    email._content = json.dumps({"id": MARK, "message": f"{MARK}@example.com"}).encode()
    storage = InMemoryStorage()
    storage.save(pictures.object_name(PICTURE_KEY, 128), ContentFile(MARK.encode()))
    answer = client.OutboundResponse(
        status=403 if fails else 200,
        headers=client.ResponseHeaders({"x-made-up": MARK}),
        body=MARK.encode(),
    )

    def picture_storage() -> InMemoryStorage:
        if fails:
            error = {
                "Error": {"Code": MARK, "Message": f"https://{MARK}/"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            }
            raise ClientError(error, MARK)
        return storage

    def fetch_range(prefix: str) -> str:
        if fails:
            raise URLError(f"https://{MARK}/{prefix}")
        return "0" * 35 + ":0"

    patch.setattr(requests.Session, "request", lambda *args, **kwargs: email)
    patch.setattr(pictures, "picture_storage", picture_storage)
    patch.setattr(breached, "fetch_range", fetch_range)
    patch.setattr(push, "_post", lambda *args: answer)
    patch.setattr(status_page_alert, "_get", lambda url: answer)


def _device_keys() -> dict[str, str]:
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    device = key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return {"p256dh": b64url(device), "auth": b64url(MARK.zfill(16).encode())}


def _call_each_service(at: datetime) -> None:
    row = QueuedEmail.objects.create(
        template="account/email/password_reset_key",
        from_email=f"OPEN <{MARK}@example.com>",
        to=f"{MARK}@example.com",
        subject=MARK,
        body=MARK,
    )
    send_queued_email.delay(row.pk)
    with suppress(pictures.PictureStorageError):
        pictures.read_object(PICTURE_KEY, 128)
    breached.is_breached(MARK)
    subscription = PushSubscription(endpoint=PUSH_ENDPOINT, **_device_keys())
    push.deliver(subscription, {"kind": MARK, "url": f"/{MARK}"}, now=at)
    status_page_alert._read(at)


def run_marked_deliveries(at: datetime) -> None:
    """An email and a push with each end, through the real tasks (#811).

    The emails, their templates, the devices, and the errors are marked. A day
    and an hour then hold every count that ``config.delivery_counts`` makes.
    """
    # Their own log lines name a row, which is not a part of the dashboard.
    with (
        _quiet("celery.app.trace"),
        _quiet("apps.emails.tasks"),
        _quiet("apps.notifications.tasks"),
        pytest.MonkeyPatch.context() as patch,
        override_settings(EMAIL_BACKEND=backends.PATH),
    ):
        patch.setattr(delivery_counts, "_time", at.timestamp)
        patch.setattr(notification_tasks, "push_enabled", lambda: True)
        # A retry is asked for, and nothing runs it.
        for task in (send_queued_email, notification_tasks.deliver_push):
            patch.setattr(task, "retry", lambda **options: Retry(MARK))
        for error in (
            None,
            AnymailRecipientsRefused(f"{MARK}@example.com"),
            OSError(MARK),
        ):
            backends.reset(error)
            row = _marked_email()
            with suppress(Retry):
                send_queued_email.run(row.pk)
        backends.reset()
        old = _marked_email()
        QueuedEmail.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=4)
        )
        sweep_queued_emails()
        for status in (201, 400, 503, 410):
            _push_to_a_marked_device(patch, status)


def _marked_email() -> QueuedEmail:
    return QueuedEmail.objects.create(
        template=f"account/email/{MARK}",
        from_email=f"OPEN <{MARK}@example.com>",
        to=f"{MARK}@example.com",
        subject=MARK,
        body=MARK,
    )


def _push_to_a_marked_device(patch: pytest.MonkeyPatch, status: int) -> None:
    answer = client.OutboundResponse(
        status=status, headers=client.ResponseHeaders({}), body=MARK.encode()
    )
    patch.setattr(push, "_post", lambda *args: answer)
    device = PushSubscription.objects.create(
        account=UserFactory.create(),
        endpoint=f"{PUSH_ENDPOINT}-{status}",
        endpoint_hash=hashlib.sha256(f"{MARK}{status}".encode()).hexdigest(),
        **_device_keys(),
    )
    with suppress(Retry):
        notification_tasks.deliver_push.run(
            device.pk, device.account_id, MARK, f"/{MARK}"
        )
    device.delete()


def run_marked_requests(at: datetime) -> None:
    """Requests with marked data in the path, the query, the headers, the body,
    the answer, and the error, through the counters' middleware (#808).

    They leave each thing that a request can: every area, a slow request, a
    server error, a 429, and a partner's refused fields.
    """
    code = IssuedCode.objects.values_list("code", flat=True).first() or MARK
    refused = JsonResponse(
        {
            "code": "validation_error",
            "message": MARK,
            "errors": [
                {"field": f"body.{MARK}", "code": one, "message": MARK}
                for one in ("tie", MARK)
            ],
        },
        status=422,
    )

    def fail(request: HttpRequest) -> HttpResponse:
        raise RuntimeError(f"{MARK} {request.body!r}")

    clock = itertools.count(step=2)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(request_counters, "_time", at.timestamp)
        patch.setattr(request_counters, "_clock", lambda: float(next(clock)))
        for path in (
            f"/api/v1/players/{code}",
            "/api/v1/partner/matches",
            "/api/v1/status/ratings",
            "/_allauth/app/v1/auth/login",
            f"/{MARK}/{code}/{MARK}@example.com",
        ):
            for answer in (
                lambda _: HttpResponse(MARK),
                lambda _: HttpResponse(MARK, status=429),
                lambda _: refused,
                fail,
            ):
                request = RequestFactory().generic(
                    "POST" if "matches" in path or "login" in path else "GET",
                    path,
                    json.dumps({"email": f"{MARK}@example.com", "code": code}),
                    content_type="application/json",
                    query_params={"token": MARK, "email": f"{MARK}@example.com"},
                    headers={"Authorization": f"Bearer {MARK}", "X-Made-Up": code},
                    REMOTE_ADDR=IP_ADDRESSES[0],
                )
                with suppress(RuntimeError):
                    request_counters.RequestCountersMiddleware(answer)(request)
        request_counters._look(request_counters._here(), at.timestamp() // 300 * 300)
        request_counters.note("restarts")
        request_counters.note("timeouts")
        request_counters.flush()


def _run_and_die() -> None:
    """The process ends during the run, so its entry stays."""
    with pytest.raises(SystemExit):
        run_task("exit")


def run_marked_exchange(at: datetime) -> None:
    """A failed token exchange of a caller with the MCP server's secret, whose
    every other value is marked (#945). Without the secret it is another kind
    of refusal, which ``run_marked_refusals`` has."""
    secret = rotate_secret().raw
    with _quiet("django.request"), pytest.MonkeyPatch.context() as patch:
        patch.setattr(security_counts, "_time", at.timestamp)
        response = exchange(MARK, secret)
    assert response.status_code == 400


def run_marked_refusals(at: datetime) -> None:
    """One refusal of each kind, through the real views, by a client whose
    every value is marked, and the mark of the readiness check (#816).

    The limits of the sign-in views keep their own keys in the cache, which
    were there before and are not a part of the dashboard. So only the
    commands of the counters are recorded meanwhile. The log lines of the
    requests are not a part of it either.
    """
    known = verified_account(email=f"{MARK}.{uuid4().hex}@example.com")
    enroll_totp(known)
    sender: dict[str, Any] = {
        "REMOTE_ADDR": IP_ADDRESSES[0],
        "headers": {"user-agent": f"{MARK} browser", "referer": f"https://{MARK}/"},
    }
    login = "/_allauth/app/v1/auth/login"
    with (
        _quiet("django.request"),
        _quiet("apps.outbound_http.client"),
        pytest.MonkeyPatch.context() as patch,
        # A cache of its own, so no limit is used up already.
        override_settings(
            OAUTH_TOKEN_THROTTLE_PER_MINUTE=1,
            CACHES={
                "default": {
                    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                    "LOCATION": "refusals",
                }
            },
        ),
    ):
        patch.setattr(LocMemCache, "_set", _cache_set)
        patch.setattr(security_counts, "_time", at.timestamp)
        cache.clear()
        web = Client(**sender)
        web.get("/api/v1/health/ready")

        def post(path: str, data: dict[str, str], **headers: str) -> Any:
            return web.post(
                path, data, content_type="application/json", headers=headers
            )

        for email in (known.email, f"{MARK}.nobody@example.com"):
            post(login, {"email": email, "password": MARK})
        token = post(login, {"email": known.email, "password": PASSWORD}).json()
        post(
            "/_allauth/app/v1/auth/2fa/authenticate",
            {"code": "000000"},
            **{"x-session-token": token["meta"]["session_token"]},
        )
        for _ in range(2):
            # The second one is over the limit.
            web.post(
                "/oauth/token/",
                {
                    "client_id": MARK,
                    "client_secret": MARK,
                    "grant_type": "client_credentials",
                },
            )
            web.post("/oauth/exchange/", {"subject_token": MARK, "grant_type": MARK})
        web.get("/api/v1/partner/matches", headers={"authorization": f"Bearer {MARK}"})
        web.get("/api/v1/me/player-code", headers={"authorization": f"Bearer {MARK}"})
        with suppress(client.DestinationRefused):
            client.request("GET", f"http://{MARK}.example.com/{MARK}")
        web.force_login(known)
        web.get(reverse("admin:index"), {"q": MARK})


@contextmanager
def _quiet(name: str) -> Iterator[None]:
    logger = logging.getLogger(name)
    logger.disabled = True
    try:
        yield
    finally:
        logger.disabled = False


def run_collectors() -> None:
    """Every collector, three times, and the daily roll-up between the days."""
    now = timezone.now()
    # In the last whole hour before each run, so its numbers are complete.
    run_marked_tasks(now - timedelta(days=1, hours=1))
    run_marked_tasks(now - timedelta(hours=1))
    run_marked_tasks(now)
    for at in (now - timedelta(days=1, hours=1), now - timedelta(hours=1), now):
        run_marked_calls(at)
        run_marked_deliveries(at)
        run_marked_refusals(at)
        run_marked_exchange(at)
        run_marked_requests(at)
        # The last whole 5 minutes, which the last run stores.
        run_marked_requests(at - timedelta(minutes=5))
    services.take_samples(now - timedelta(days=1))
    # The rates of the data stores need the run 5 minutes before.
    services.take_samples(now - timedelta(minutes=5))
    services.take_samples(now)
    services.roll_up(now)


def check_samples() -> list[str]:
    """Every column of every stored row but its own id."""
    problems = []
    stored: set[str] = set()
    tables: tuple[type[models.Model], ...] = (Sample, DailySample)
    for table in tables:
        columns = [f.name for f in table._meta.concrete_fields if not f.primary_key]
        for row in table._default_manager.values(*columns):
            stored.add(row["metric"])
            text = " ".join(_text(value) for value in row.values())
            problems += _found(f"a sample of {row['metric']}", text)
    return [
        *dict.fromkeys(problems),
        *(
            f"not tested: {metric.name} stored nothing"
            for metric in registry.metrics()
            if metric.name not in stored
        ),
    ]


# The reviewed lists


def check_metrics(reviewed: Mapping[str, ReviewedMetric]) -> list[str]:
    metrics = {metric.name: metric for metric in registry.metrics()}
    problems = [f"{name} is not reviewed" for name in metrics.keys() - reviewed.keys()]
    for name, entry in reviewed.items():
        metric = metrics.get(name)
        if metric is None:
            problems.append(f"{name} is reviewed but does not exist")
            continue
        if set(metric.labels) != set(entry.labels):
            problems.append(f"{name} has other labels than reviewed")
        if metric.seen_by != entry.seen_by:
            problems.append(f"{name} is seen by others than reviewed")
        if not entry.why.strip():
            problems.append(f"{name} has no reason")
    return problems


def facts_and_sections(tab: Tab) -> tuple[Fact | Section, ...]:
    return (*tab.facts, *tab.sections)


def check_open_parts(
    tabs: Iterable[Tab], reviewed: Mapping[tuple[str, str], str]
) -> list[str]:
    """Each fact and section for all staff, and each chart that opens a metric
    that they may not see. This is what finds a new tab without a permission:
    the server does what the part declares."""
    tabs = list(tabs)
    parts = {
        (tab.slug, part.title)
        for tab in tabs
        for part in facts_and_sections(tab)
        if part.seen_by == ALL_STAFF
    } | {
        (tab.slug, chart.title)
        for tab in tabs
        for chart in tab.charts
        for name in chart.metrics
        if chart.line_seen_by(name) == ALL_STAFF
        and registry.get_metric(name).seen_by != ALL_STAFF
    }
    return [
        *(
            f"{tab}: {title!r} is open to all staff and not reviewed"
            for tab, title in sorted(parts - reviewed.keys())
        ),
        *(
            f"{tab}: {title!r} is reviewed but not open to all staff"
            for tab, title in sorted(reviewed.keys() - parts)
        ),
        *(
            f"{tab}: {title!r} has no reason"
            for (tab, title), why in reviewed.items()
            if not why.strip()
        ),
    ]


# The pages


def page_url(slug: str = "", time_range: TimeRange = TimeRange.DAY) -> str:
    path = (
        reverse("admin:operations_tab", args=[slug])
        if slug
        else reverse("admin:operations")
    )
    return f"{path}?range={time_range.slug}"


def check_page(html: str) -> list[str]:
    """The whole page, but the admin's header, which shows staff their own
    address on every admin page."""
    return find_personal_data(
        re.sub(r'<div id="user-tools">.*?</div>', "", html, count=1, flags=re.DOTALL)
    )


def _may_see_any(account: "_User", seen_by: Iterable[str]) -> bool:
    return any(_may_see(account, one) for one in seen_by)


def _may_see(account: "_User", seen_by: str) -> bool:
    """OD26, worked out here and never with ``dashboard.may_see``."""
    if seen_by == ALL_STAFF:
        return True
    if seen_by == SUPERUSERS:
        return account.is_superuser
    return seen_by in account.get_all_permissions()


def check_access(client: Client, account: "_User", tabs: Iterable[Tab]) -> list[str]:
    """What this person gets for each tab, in each form of the page.

    ``client`` is signed in as ``account``.
    """
    problems = []
    overviews = []
    for headers in ({}, FRAGMENT, REFRESH):
        response = client.get(page_url(), headers=headers)
        overviews.append(response.content.decode())
        expected = 200 if account.is_staff else 404
        if response.status_code != expected:
            problems.append(
                f"the overview answers {response.status_code}, not {expected}"
            )
    for tab in tabs:
        parts = {
            **{
                f'<th scope="row">{escape(part.title)}</th>': (part.seen_by,)
                for part in tab.facts
            },
            **{f'id="ops-{slugify(p.title)}"': (p.seen_by,) for p in tab.sections},
            # One chart may have lines of several metrics.
            **{f'id="{part.id}"': part.seen_by_any_of for part in tab.charts},
        }
        visible = [mark for mark, who in parts.items() if _may_see_any(account, who)]
        opens = account.is_staff and bool(visible)
        expected = 200 if opens else 403 if account.is_staff else 404
        for headers in ({}, FRAGMENT, REFRESH):
            response = client.get(page_url(tab.slug), headers=headers)
            if response.status_code != expected:
                problems.append(
                    f"{tab.slug} answers {response.status_code}, not {expected}"
                )
                continue
            html = response.content.decode()
            problems += [
                f"{tab.slug} {'hides' if mark in visible else 'shows'} {mark}"
                for mark in parts
                if opens and (mark in html) != (mark in visible)
            ]
        on_overview = {
            f'id="tile-{tab.slug}"': opens,
            f'id="operations-tab-{tab.slug}"': opens,
            **{
                f'id="{chart.id}"': account.is_staff
                and _may_see_any(account, chart.seen_by_any_of)
                for chart in tab.charts
                if chart.on_overview
            },
        }
        problems += [
            f"the overview {'hides' if expected_there else 'shows'} {mark}"
            for mark, expected_there in on_overview.items()
            for html in overviews
            if (mark in html) != expected_there
        ]
    return list(dict.fromkeys(problems))


# Nothing from another host

_LOADS: Final = frozenset(
    {
        *("src", "srcset", "poster", "data", "action", "formaction", "background"),
        *("hx-get", "hx-post", "hx-put", "hx-patch", "hx-delete", "data-url"),
    }
)
_HREF_LOADS: Final = frozenset({"link", "use", "image", "base"})
_HOST: Final = "http://testserver"

# Comments and data: values, which load nothing, or a string to keep whole:
# it may hold the sign that begins a comment.
_CSS_SKIPPED: Final = re.compile(
    r"""/\*.*?\*/|"data:[^"]*"|'data:[^']*'|url\(\s*data:[^)]*\)"""
    r"""|("[^"]*"|'[^']*')""",
    re.IGNORECASE | re.DOTALL,
)
_CSS_ESCAPE: Final = re.compile(r"\\(?:([0-9a-f]{1,6})\s?|(.))", re.IGNORECASE)
_CSS_HOST: Final = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//[^\s\"')]+", re.IGNORECASE)


def _css_urls(css: str) -> list[str]:
    """Each address with a host in ``css``, however it is written."""
    kept = _CSS_SKIPPED.sub(lambda found: found[1] or " ", css)
    plain = _CSS_ESCAPE.sub(
        lambda found: found[2] or chr(min(int(found[1], 16), 0x10FFFF)), kept
    )
    return _CSS_HOST.findall(plain)


class _Loads(HTMLParser):
    """Each address that the browser loads or sends to without a click on a
    plain link. A plain link may lead out of OPEN."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.stylesheets: list[str] = []
        # What each meta refresh says. The dashboard has none (OD27).
        self.refreshes: list[str] = []
        # The text of each style element and attribute.
        self.css: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        self._in_style = tag == "style"
        if self._in_style:
            self.css.append("")
        for name, value in values.items():
            if name == "srcset":
                self.urls += [one.split()[0] for one in value.split(",") if one.strip()]
            elif name in _LOADS or (
                name in ("href", "xlink:href") and tag in _HREF_LOADS
            ):
                self.urls.append(value)
            elif name == "style":
                self.css.append(value)
        if tag == "link" and "stylesheet" in values.get("rel", ""):
            self.stylesheets.append(values.get("href", ""))
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            self.refreshes.append(values.get("content", ""))

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.css[-1] += data

    def handle_endtag(self, tag: str) -> None:
        self._in_style = False


def _is_elsewhere(url: str) -> bool:
    if url.startswith("data:"):
        return False
    target = urlsplit(urljoin(f"{_HOST}/", url.strip()))
    return f"{target.scheme}://{target.netloc}" != _HOST


def check_no_other_host(html: str, headers: Mapping[str, str]) -> list[str]:
    """The page, our stylesheets, and what the policy would let it load."""
    page = _Loads()
    page.feed(html)
    page.close()
    urls = [*page.urls, *(url for css in page.css for url in _css_urls(css))]
    problems = [
        *(f"the page loads {url}" for url in urls if _is_elsewhere(url)),
        *(f"the page loads by a meta refresh: {one}" for one in page.refreshes),
    ]
    for href in page.stylesheets:
        path = finders.find(urlsplit(href).path.partition("/static/")[2])
        if path is None:
            problems.append(f"not tested: the stylesheet {href}")
            continue
        problems += [
            f"{href} loads {url}"
            for url in _css_urls(Path(path).read_text())
            if _is_elsewhere(url)
        ]
    policy = headers.get("Content-Security-Policy") or headers.get(
        "Content-Security-Policy-Report-Only", ""
    )
    if not policy:
        problems.append("the page has no Content Security Policy")
    elif "default-src" not in [
        one.split()[0] for one in policy.split(";") if one.split()
    ]:
        problems.append("the policy has no default-src")
    problems += [
        f"the policy allows {source}"
        for directive in policy.split(";")
        for source in directive.split()[1:]
        if source not in ("'self'", "'none'", "data:")
    ]
    return problems


# The broker


def fake_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up parts of the dashboard. No test asks Valkey, and what
    Postgres has counted does not move inside a test's transaction."""
    names = operations._queue_names()
    monkeypatch.setattr(
        operations, "broker_queue_sizes", lambda: dict.fromkeys(names, 2)
    )
    # As a worker answers: its name holds the host, and must not get further.
    replies = [{f"celery@{MARK}-host": [{"name": name} for name in names]}]
    monkeypatch.setattr(operations, "_worker_replies", lambda: replies)
    monkeypatch.setattr(operations, "valkey_version", lambda: "8.1.4")
    calls = itertools.count(1)
    # INFO holds hosts and paths, which must not get further either.
    names_of_info = ("executable", "config_file", "master_host", "client_name")

    def info() -> dict[str, object]:
        more = next(calls)
        grown = {
            name: number + more
            for name, number in VALKEY_INFO.items()
            if isinstance(number, int)
        }
        # Up for at least the 5 minutes between two runs.
        grown["uptime_in_seconds"] += 300 * more
        return {**grown, **dict.fromkeys(names_of_info, f"/{MARK}")}

    count = data_stores.postgres_counters

    def counters() -> data_stores.PostgresCounters:
        found, more = count(), next(calls)
        return replace(found, committed=found.committed + more, hits=found.hits + more)

    monkeypatch.setattr(data_stores, "_read_info", info)
    monkeypatch.setattr(data_stores, "postgres_counters", counters)
