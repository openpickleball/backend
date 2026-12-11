"""A suspension that commits while a direct submission waits refuses it
(#555, ADR 0128).

``record_match`` reads direct authority again under the application
row's ``FOR KEY SHARE`` lock (``hold_direct_authority``). A suspension
holds the row ``FOR UPDATE`` until it commits, so the submission waits
and then sees the application suspended. Runs in real transactions; the
suspension is a raw write, so no Audit Event is left for the teardown's
flush. Made-up data only.
"""

import threading

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.matches.models import Match, MatchFormat, MatchType
from apps.matches.permissions import MatchPermissionDenied, has_direct_authority
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.partners.models import PartnerApplication
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_suspension_committed_while_record_match_waits_refuses_it() -> None:
    application = direct_application()
    players = [PlayerFactory.create() for _ in range(4)]
    locked = threading.Event()
    release = threading.Event()
    outcome: list[str] = []

    def suspend() -> None:
        try:
            with transaction.atomic():
                PartnerApplication.objects.select_for_update().get(pk=application.pk)
                locked.set()
                release.wait(timeout=10)
                PartnerApplication.objects.filter(pk=application.pk).update(
                    suspended_at=timezone.now()
                )
        finally:
            connection.close()

    def submit() -> None:
        try:
            locked.wait(timeout=10)
            record_match(
                format=MatchFormat.DOUBLES,
                team_a=players[:2],
                team_b=players[2:],
                games=WORKFLOW_GAMES,
                played_on=WORKFLOW_PLAYED_ON,
                submitted_by_application=application,
                match_type=MatchType.TOURNAMENT,
            )
            outcome.append("recorded")
        except MatchPermissionDenied:
            outcome.append("refused")
        finally:
            connection.close()

    suspender = threading.Thread(target=suspend)
    submitter = threading.Thread(target=submit)
    suspender.start()
    submitter.start()
    # The submission passes its first check (the suspension has not
    # committed) and then waits on the application row.
    submitter.join(timeout=1)
    release.set()
    suspender.join(timeout=30)
    submitter.join(timeout=30)

    assert outcome == ["refused"]
    assert not Match.objects.exists()
    assert not has_direct_authority(application)
