"""Writes that race an application's revocation (#559, ADR 0128).

The revocation holds the application row ``FOR UPDATE``. A submission and
a player's confirmation of a trial match take that row ``FOR KEY SHARE``
last, so each waits for the other (seen in ``pg_stat_activity``) and then
sees what it committed, and no pair waits on each other in a circle. Runs
in real transactions with the Audit Events switched off, so no audit row
is left for the teardown's flush. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches import services, workflow
from apps.matches.models import BulkVoidRun, Match, MatchConfirmation, MatchStatus
from apps.matches.tests.factories import direct_application
from apps.matches.tests.test_application_trial_race import _race, _record
from apps.matches.workflow import MatchStateError, confirm_match
from apps.partners import approval
from apps.partners.approval import revoke_application
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import services as rating_services

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Made-up revocation reason."


@pytest.fixture(autouse=True)
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    for module in (services, workflow, approval, deletion, rating_services):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def revoker() -> User:
    account: User = UserFactory.create(mfa=True)
    # An earlier transactional test's flush can leave no permission rows.
    permission, _created = Permission.objects.get_or_create(
        codename="review_partnerapplication",
        content_type=ContentType.objects.get_for_model(PartnerApplication),
        defaults={"name": "Can review partner applications"},
    )
    account.user_permissions.add(permission)
    return account


def _stored(match: Match) -> Match:
    return Match.objects.get(pk=match.pk)


def test_a_confirmation_in_flight_counts_and_stays(
    players: list[Player], revoker: User
) -> None:
    application = direct_application()
    match = _record(application, players)
    confirm_match(match, actor=players[0].account)

    waited = _race(
        lambda: confirm_match(match, actor=players[2].account),
        lambda: revoke_application(application, actor=revoker, reason=REASON),
    )

    assert waited
    assert _stored(match).status == MatchStatus.CONFIRMED
    application.refresh_from_db()
    assert application.revoked_at is not None
    assert not BulkVoidRun.objects.exists()


def test_a_confirmation_that_waits_on_the_revocation_is_refused(
    players: list[Player], revoker: User
) -> None:
    application = direct_application()
    match = _record(application, players)
    confirm_match(match, actor=players[0].account)
    refused: list[bool] = []

    def confirm() -> None:
        try:
            confirm_match(match, actor=players[2].account)
        except MatchStateError:
            refused.append(True)

    waited = _race(
        lambda: revoke_application(application, actor=revoker, reason=REASON), confirm
    )

    assert waited
    assert refused == [True]
    assert MatchConfirmation.objects.filter(match=match).count() == 1
    # The task ran at the revocation's commit (eager in tests).
    assert _stored(match).status == MatchStatus.VOIDED


def test_a_submission_in_flight_is_in_the_runs_scope(
    players: list[Player], revoker: User
) -> None:
    application = direct_application()

    waited = _race(
        lambda: _record(application, players),
        lambda: revoke_application(application, actor=revoker, reason=REASON),
    )

    assert waited
    match = Match.objects.get()
    run = BulkVoidRun.objects.get()
    assert run.last_match_id == match.pk
    assert (run.voided, run.skipped) == (1, 0)
    assert match.status == MatchStatus.VOIDED


def test_the_owners_confirmation_never_deadlocks_with_their_account_deletion(
    players: list[Player],
) -> None:
    """The owner plays in their own application's match. Deleting their
    Account locks the Account, the Player, and then the application."""
    application = direct_application(user=players[2].account)
    match = _record(application, players)
    confirm_match(match, actor=players[0].account)

    waited = _race(
        lambda: confirm_match(match, actor=players[2].account),
        lambda: delete_account(players[2].account, actor=players[2].account),
    )

    assert waited
    assert _stored(match).status == MatchStatus.CONFIRMED
