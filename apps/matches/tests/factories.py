"""Factories for Matches, their participants, and their games.

Made-up data only, never real player data.
"""

from datetime import date
from typing import Any

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from factory.declarations import LazyFunction, SubFactory, Trait
from factory.django import DjangoModelFactory
from factory.helpers import post_generation
from faker import Faker

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.matches import workflow
from apps.matches.models import (
    BestOf,
    ConfirmationDecision,
    Game,
    GameTarget,
    Match,
    MatchConfirmation,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    MatchType,
    ScoringType,
    Team,
    source_match_type,
)
from apps.matches.permissions import Actor
from apps.matches.services import derive_rating_format, match_fingerprint
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

_faker = Faker()

# Where the hooks keep the rows they chose until insert_rows saves them.
_PLANNED_PARTICIPANTS = "_factory_planned_participants"
_PLANNED_GAMES = "_factory_planned_games"
# Set when no rating format was passed, so insert_rows derives one.
_DERIVE_RATING_FORMAT = "_factory_derive_rating_format"

PLAYERS_PER_TEAM = {MatchFormat.SINGLES: 1, MatchFormat.DOUBLES: 2}


def _played_on() -> date:
    return _faker.date_between(start_date="-1y", end_date="today")


def _external_id() -> str:
    return f"ext-{_faker.uuid4()}"


def _game_winners(best_of: int) -> list[str]:
    """Winners of each game, ending on the game that decides the match."""
    needed = best_of // 2 + 1
    winner = _faker.random_element([Team.A, Team.B])
    loser = Team.B if winner == Team.A else Team.A
    loser_wins = _faker.random_int(min=0, max=needed - 1)
    # The loser's wins fall anywhere before the deciding game.
    earlier = [winner] * (needed - 1) + [loser] * loser_wins
    _faker.random.shuffle(earlier)
    return [*earlier, winner]


class MatchParticipantFactory(DjangoModelFactory[MatchParticipant]):
    """A new Player on team A of a new Match that has no other players."""

    class Meta:
        model = MatchParticipant

    # factory_boy's declarations carry no type hints.
    match = SubFactory(
        "apps.matches.tests.factories.MatchFactory", games=False, participants=False
    )  # type: ignore[no-untyped-call]
    player = SubFactory(PlayerFactory)  # type: ignore[no-untyped-call]
    team = Team.A


class GameFactory(DjangoModelFactory[Game]):
    """Game 1 of a new Match that has no other games, won 11 by team A."""

    class Meta:
        model = Game

    match = SubFactory(
        "apps.matches.tests.factories.MatchFactory", games=False, participants=False
    )  # type: ignore[no-untyped-call]
    game_number = 1
    team_a_score = GameTarget.ELEVEN
    team_b_score = LazyFunction(lambda: _faker.random_int(min=0, max=9))  # type: ignore[no-untyped-call]


class MatchFactory(DjangoModelFactory[Match]):
    """A pending singles Match an Account submitted, best of 1 to 11, side-out.

    It has the players its format needs and games that decide it: each
    game's winner reaches the target and the loser stays at least 2 behind.
    Its rating format is derived from its players' divisions, as
    ``record_match`` does; with no players it is the format's base value.
    Its match type is the Event's kind, or ``rec_verified`` for a Club with
    no Event, or ``self_reported``, as ``record_match`` sets it.
    Traits: ``best_of_1``, ``best_of_3``, ``best_of_5``, ``side_out``,
    ``rally``, ``by_application`` (a Partner Application submitted it,
    with an external ID), and ``direct`` (``by_application`` with no Event
    and the app's label ``tournament``: a direct match, ADR 0128; pass
    ``submitted_by_application`` an application from
    ``direct_application`` when the test needs direct authority). Pass
    ``games=False`` or ``participants=False`` to leave those out. A match with both gets the fingerprint
    ``record_match`` would give it, so it is found as a duplicate; one
    without either has a blank fingerprint.

    The ledger guard refuses to save an existing Match again (#26), so the
    Match is inserted once, by the last hook, after its players and scores
    are chosen and its fingerprint is known. Its participants and games
    are inserted after it.
    """

    class Meta:
        model = Match
        skip_postgeneration_save = True

    class Params:
        best_of_1 = Trait(best_of=BestOf.ONE)  # type: ignore[no-untyped-call]
        best_of_3 = Trait(best_of=BestOf.THREE)  # type: ignore[no-untyped-call]
        best_of_5 = Trait(best_of=BestOf.FIVE)  # type: ignore[no-untyped-call]
        side_out = Trait(scoring_type=ScoringType.SIDE_OUT)  # type: ignore[no-untyped-call]
        rally = Trait(scoring_type=ScoringType.RALLY)  # type: ignore[no-untyped-call]
        by_application = Trait(  # type: ignore[no-untyped-call]
            submitted_by_user=None,
            submitted_by_application=SubFactory(PartnerApplicationFactory),  # type: ignore[no-untyped-call]
            external_id=LazyFunction(_external_id),  # type: ignore[no-untyped-call]
        )
        direct = Trait(  # type: ignore[no-untyped-call]
            by_application=True,
            event=None,
            match_type=MatchType.TOURNAMENT,
        )

    format = MatchFormat.SINGLES
    # Unless one is passed, insert_rows derives it from the players'
    # divisions, as record_match does, or uses the format's base value.
    rating_format = None
    # Unless one is passed, _build takes it from the Event's kind or the
    # Club, as record_match does.
    match_type = None
    played_on = LazyFunction(_played_on)  # type: ignore[no-untyped-call]
    best_of = BestOf.ONE
    game_target = GameTarget.ELEVEN
    scoring_type = ScoringType.SIDE_OUT
    submitted_by_user = SubFactory(UserFactory)  # type: ignore[no-untyped-call]

    @classmethod
    def _build(cls, model_class: type[Match], *args: Any, **kwargs: Any) -> Match:
        if kwargs.get("rating_format") is None:
            kwargs["rating_format"] = str(kwargs.get("format", MatchFormat.SINGLES))
        if kwargs.get("match_type") is None:
            event = kwargs.get("event")
            kwargs["match_type"] = (
                str(event.kind)
                if event is not None
                else source_match_type(
                    has_event=False, has_club=kwargs.get("club") is not None
                )
            )
        return model_class(*args, **kwargs)  # type: ignore[misc]

    @classmethod
    def _create(cls, model_class: type[Match], *args: Any, **kwargs: Any) -> Match:
        # Built, not saved: the insert_rows hook saves it once.
        derive = kwargs.get("rating_format") is None
        match = cls._build(model_class, *args, **kwargs)
        setattr(match, _DERIVE_RATING_FORMAT, derive)
        return match

    @post_generation  # type: ignore[untyped-decorator]
    def participants(self: Match, create: bool, extracted: Any, **kwargs: Any) -> None:
        planned: list[tuple[Player, Team]] = []
        setattr(self, _PLANNED_PARTICIPANTS, planned)
        if not create or extracted is False:
            return
        for team in Team:
            for _ in range(PLAYERS_PER_TEAM[MatchFormat(self.format)]):
                planned.append((PlayerFactory.create(), team))

    @post_generation  # type: ignore[untyped-decorator]
    def games(self: Match, create: bool, extracted: Any, **kwargs: Any) -> None:
        planned: list[tuple[int, int]] = []
        setattr(self, _PLANNED_GAMES, planned)
        if not create or extracted is False:
            return
        target = int(self.game_target)
        for winner in _game_winners(int(self.best_of)):
            loser_score = _faker.random_int(min=0, max=target - 2)
            planned.append(
                (target, loser_score) if winner == Team.A else (loser_score, target)
            )

    @post_generation  # type: ignore[untyped-decorator]
    def insert_rows(self: Match, create: bool, extracted: Any, **kwargs: Any) -> None:
        """Fingerprint the match as record_match does, then insert everything.

        Test setup only, not a ledger edit path. Runs after the participant
        and game hooks. A fingerprint passed to the factory is kept. The
        hooks' names differ from the fields', so factory_boy passes those
        values to the model instead of to a hook.
        """
        if not create:
            return
        participants: list[tuple[Player, Team]] = getattr(self, _PLANNED_PARTICIPANTS)
        games: list[tuple[int, int]] = getattr(self, _PLANNED_GAMES)
        if participants and getattr(self, _DERIVE_RATING_FORMAT, False):
            self.rating_format = derive_rating_format(
                self.format,
                [p.gender_division for p, side in participants if side == Team.A],
                [p.gender_division for p, side in participants if side == Team.B],
            )
        if not self.fingerprint and participants and games:
            teams = {
                team: [player.pk for player, side in participants if side == team]
                for team in Team
            }
            self.fingerprint = match_fingerprint(
                teams[Team.A], teams[Team.B], self.played_on, games
            )
        self.save()
        for player, team in participants:
            MatchParticipant.objects.create(match=self, player=player, team=team)
        for number, (a, b) in enumerate(games, start=1):
            Game.objects.create(
                match=self, game_number=number, team_a_score=a, team_b_score=b
            )


class DoublesMatchFactory(MatchFactory):
    """A MatchFactory match in doubles: two players per team."""

    format = MatchFormat.DOUBLES


def grant_direct_authority(application: PartnerApplication) -> PartnerApplication:
    """Give a saved, approved application a completed direct submission
    approval (#554, ADR 0128), for tests only.

    A test-only shortcut that skips ``apps.partners.approval.approve_direct``:
    no actor check, no rules, no Audit Event. It writes the direct fields
    through ``update_fields``, as the approval service does.
    """
    application.direct_approved_at = timezone.now()
    application.direct_approved_by = UserFactory.create()
    application.save(update_fields=["direct_approved_at", "direct_approved_by"])
    return application


def end_direct_trial_for_test(application: PartnerApplication) -> PartnerApplication:
    """End a direct application's trial at once (#557), for tests only.

    The daily task ``apps.partners.trials.end_direct_trials`` is the real
    way, with its conditions and Audit Event.
    """
    application.direct_trial_ended_at = timezone.now()
    application.save(update_fields=["direct_trial_ended_at"])
    return application


def direct_application(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, *, trial: bool = True, **kwargs: Any
) -> PartnerApplication:
    """A new approved application with direct authority
    (``approved_application``, then ``grant_direct_authority``), in its
    trial, as after a direct approval. Pass ``trial=False`` for one whose
    trial has ended."""
    application = grant_direct_authority(approved_application(scope_set, **kwargs))
    return application if trial else end_direct_trial_for_test(application)


def confirm_both_teams(match: Match) -> None:
    """Add a confirm row from the first player of each team, as a
    confirmed self-reported match has once both teams confirmed it.

    Test setup only, for a Match built with a factory as confirmed: one
    with no row from a team waits on that team (#647, ADR 0024).
    """
    for team in Team:
        participant = (
            MatchParticipant.objects.filter(match=match, team=team)
            .order_by("pk")
            .first()
        )
        assert participant is not None
        MatchConfirmation.objects.create(
            match=match,
            player_id=participant.player_id,
            decision=ConfirmationDecision.CONFIRM,
        )


def raw_update(match: Match, **values: Any) -> None:
    """Change a Match row as a raw write would, skipping the ledger guard.

    Test setup only: it stands in for a row written outside the workflow
    services (raw SQL, a fixture), which the ORM guard does not cover.
    """
    QuerySet(model=Match).filter(pk=match.pk).update(**values)


def mark_confirmed(match: Match) -> Match:
    """Confirm a stored match as a raw write would, and return it.

    Test setup only: for a hold by a player's report, which holds a trusted
    match only once it is confirmed (ADR 0148), when the test is not about
    how it was confirmed. No signal, notice, or Audit Event.
    """
    raw_update(match, status=MatchStatus.CONFIRMED)
    return match


def confirmed_by_duplicate(
    match: Match, application: PartnerApplication, *, rule: str | None = None
) -> Match:
    """Confirm a pending report as ``application``'s duplicate did before
    #712, and return it.

    Test setup only. A match with an external ID no longer confirms a
    report (ADR 0148), but one confirmed that way stays the answer to the
    application's retry. ``rule`` is ``direct_duplicate`` for a direct match.
    """
    raw_update(match, status=MatchStatus.CONFIRMED)
    record_event(
        action=AuditAction.MATCH_CONFIRM,
        target=match,
        before={"status": "pending"},
        after={"status": "confirmed"} | ({} if rule is None else {"rule": rule}),
        actor_application=application,
    )
    match.refresh_from_db()
    return match


def void_for_test(match: Match, *, actor: Actor | None = None) -> Match:
    """Void ``match`` as the workflow services do, without a permission check.

    Test setup only, not a service: no workflow function voids a single
    Match without its own rule (#327; ``workflow.void_match``, #33, checks
    ``can_void_match``). It takes the lineup and row locks
    as the services do (``workflow._lock``) and voids through
    ``workflow._void``, so the Match gets one ``match.void`` Audit Event
    with ``actor`` and no reason, and sends the same signals. A voided
    Match gets ``MatchStateError``.
    """
    with transaction.atomic():
        locked = workflow._lock(match)
        if locked.status == MatchStatus.VOIDED:
            raise workflow.MatchStateError
        workflow._void(locked, action=AuditAction.MATCH_VOID, actor=actor, reason="")
        return locked
