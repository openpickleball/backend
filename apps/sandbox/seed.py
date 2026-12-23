"""Seed a local partner sandbox with one fixed, made-up data set (#74).

``sandbox_setup`` calls ``seed()`` only in a sandbox deployment
(``OPEN_SANDBOX`` and DEBUG on, ADR 0114). Every partner gets the same
data: one owner Account, one verified Organizer it administers, one Club
that grants the Organizer and the application, one Event, the Partner
Application with the published sandbox credentials, made-up Players with
confirmed platform player links, and Event matches the application
submitted. Every name and address is made up, on the reserved
``sandbox.invalid`` domain (CLAUDE.md, hard rule 1).

The production image holds no development package, so this module uses
plain model and service code only, never factory_boy or Faker. The
Organizer is verified through ``verify_organizer()`` by a sandbox
moderator Account, links are made and confirmed through the platform
link services by the Organizer's admin, and matches go through
``record_match()``, ``dispute_match()``, and ``void_match()``, the
paths real data takes. Five steps are test setup, not real paths, done
with ``update_fields`` exactly as the test helpers do: the Organizer's
trial ends at once (``end_trial_for_test``), the application is approved
as submitter with no moderator review, as ADR 0114 decides for the
sandbox, it is approved for direct submission the same way, so a partner
can try a match with no Event (#561, ADR 0128), which stays pending
because the application stays in its trial (#557), it is approved for
Log in with OPEN the same way, with the one https redirect URI
``SANDBOX_REDIRECT_URI`` (#597, ADR 0115), and it stays marked
``is_sandbox`` (so it acts only in a sandbox deployment,
``PartnerApplication.is_approved``). The Club's grants to the Organizer
and to the application (#556) are created directly too, with no Club
admin, so a direct match may name the Club. One made-up player is
aged 15, to show that a partner sees a player aged 13 to 17 like an
adult (ADR 0123). Each player's Account signs in with the published
password ``SANDBOX_PLAYER_PASSWORD`` and its email
``sandbox-player-N@sandbox.invalid``, has no two-factor method, and has
accepted the current agreements, as signup records them, so a partner
can link a player through the OPEN app's sign-in and consent pages. The
owner and the moderator keep unusable passwords.

One more step is test setup: ``SANDBOX_CARD_PLAYER`` starts with a Link
Consent for ``ratings:read``, written directly, so a partner can show a
rating card (#717, ADR 0149) before building Log in with OPEN. It holds
that one scope, so the consent page still appears for a request with more.
The application's cards show on ``SANDBOX_CARD_ORIGIN`` only.

``SANDBOX_CLIENT_ID``, ``SANDBOX_CLIENT_SECRET``, and
``SANDBOX_PLAYER_PASSWORD`` are published, sandbox-only values, not
secrets, like ``seed_dev_data``'s ``DEV_PASSWORD``: an application marked
``is_sandbox`` never gets a token outside a sandbox deployment, and
production never holds this one or these Accounts.
"""

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from allauth.account.models import EmailAddress
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import transaction
from django.utils import timezone

from apps.accounts.agreements import current_versions, record_acceptance
from apps.audit.access import save_access_row
from apps.clubs.models import (
    Club,
    ClubOrganizerGrant,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerMember,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.services import verify_organizer
from apps.events.models import Event, EventKind
from apps.matches.models import (
    BestOf,
    GameTarget,
    Match,
    MatchFormat,
    MatchStatus,
    ScoringType,
)
from apps.matches.services import record_match
from apps.matches.workflow import dispute_match, void_match
from apps.partners.models import (
    APPROVAL_FIELDS,
    DIRECT_FIELDS,
    LINKING_FIELDS,
    ClubApplicationGrant,
    LinkConsent,
    PartnerApplication,
)
from apps.partners.scopes import LINKING_SCOPES, SCOPE_SETS, Scope, ScopeSet
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.platform_links.services import confirm_link, create_link
from apps.players.age import age_limit_date
from apps.players.models import GenderDivision, Player
from apps.players.services import create_player
from apps.ratings.models import RatingReplay
from apps.ratings.services import recompute_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# The published sandbox credentials. Not secrets: see the module docstring.
SANDBOX_CLIENT_ID = "open-sandbox-client"
SANDBOX_CLIENT_SECRET = "open-sandbox-client-secret-published-for-local-testing"  # noqa: S105 - published, require_sandbox() refuses elsewhere
# Where the sandbox's web service listens (sandbox/compose.yaml).
SANDBOX_BASE_URL = "http://localhost:8000"
# Where the OPEN app runs locally (`pnpm dev`, the compose file's
# FRONTEND_URL). Its sign-in and consent pages serve Log in with OPEN.
SANDBOX_APP_URL = "http://localhost:5173"
# The one registered redirect URI for Log in with OPEN: https only, as in
# production (ADR 0115).
SANDBOX_REDIRECT_URI = "https://localhost:8443/callback"
# Every seeded player signs in with this published, sandbox-only password.
SANDBOX_PLAYER_PASSWORD = "open-sandbox-player-password"  # noqa: S105 - published, require_sandbox() refuses elsewhere

# The seeded player, rated in singles and doubles, who linked the application
# for its rating card (#717). Every other seeded player's card is the neutral
# one until they link it.
SANDBOX_CARD_PLAYER = "sandbox-player-1"
# Where the partner's own page runs to show that card
# (docs/partners/sandbox.md, "Show a rating card").
SANDBOX_CARD_ORIGIN = "http://localhost:8081"

DOMAIN = "sandbox.invalid"
OWNER_EMAIL = f"sandbox-owner@{DOMAIN}"
MODERATOR_EMAIL = f"sandbox-moderator@{DOMAIN}"
ORGANIZER_NAME = "OPEN Sandbox Organizer"
CLUB_NAME = "OPEN Sandbox Club"
EVENT_NAME = "OPEN Sandbox League"
APPLICATION_NAME = "OPEN Sandbox App"
EXTERNAL_ID_PREFIX = "sandbox-seed-"
CITY = "Sandbox City"
REGION = "Sandbox Region"


class PlayerKind(StrEnum):
    """What a seeded Player shows a partner."""

    SHARED = "shared"
    AGED_13_TO_17 = "aged_13_to_17"


@dataclass(frozen=True)
class PlayerSpec:
    """One seeded Player: made-up names, age, division, and platform ID."""

    platform_player_id: str
    first_name: str
    last_name: str
    age: int
    gender_division: str
    kind: PlayerKind = PlayerKind.SHARED

    @property
    def email(self) -> str:
        return f"{self.platform_player_id}@{DOMAIN}"


_M = GenderDivision.MENS
_W = GenderDivision.WOMENS

# Made-up names only.
SANDBOX_PLAYERS: tuple[PlayerSpec, ...] = (
    PlayerSpec("sandbox-player-1", "Avery", "Example", 34, _W),
    PlayerSpec("sandbox-player-2", "Blake", "Sample", 41, _M),
    PlayerSpec("sandbox-player-3", "Casey", "Placeholder", 27, _W),
    PlayerSpec("sandbox-player-4", "Devon", "Mockley", 52, _M),
    PlayerSpec("sandbox-player-5", "Emery", "Testwell", 23, _W),
    PlayerSpec("sandbox-player-6", "Finley", "Demo", 38, _M),
    PlayerSpec("sandbox-player-7", "Harper", "Fixture", 45, _W),
    PlayerSpec("sandbox-player-8", "Jordan", "Seedling", 30, _M),
    PlayerSpec(
        "sandbox-player-9", "Quinn", "Youngfield", 15, _W, PlayerKind.AGED_13_TO_17
    ),
    PlayerSpec("sandbox-player-10", "Morgan", "Quietly", 36, _M),
)


@dataclass(frozen=True)
class MatchSpec:
    """One seeded match: the teams by index into ``SANDBOX_PLAYERS``, the
    games, how many days ago it was played, and what happens to it."""

    team_a: tuple[int, ...]
    team_b: tuple[int, ...]
    games: tuple[tuple[int, int], ...]
    days_ago: int
    then: MatchStatus = MatchStatus.CONFIRMED


# Each is played at least a day inside the 30-day limit on a new match
# (#594), so a setup that crosses midnight UTC still records them all.
SANDBOX_MATCHES: tuple[MatchSpec, ...] = (
    MatchSpec((0,), (1,), ((11, 7),), 29),
    MatchSpec((2,), (3,), ((11, 9),), 28),
    MatchSpec((0, 1), (2, 3), ((11, 5), (8, 11), (11, 6)), 27),
    MatchSpec((4, 5), (6, 7), ((11, 4), (11, 8)), 26),
    MatchSpec((4,), (5,), ((6, 11),), 25),
    MatchSpec((6,), (7,), ((11, 3),), 24),
    MatchSpec((0, 4), (1, 5), ((11, 9),), 23),
    MatchSpec((2,), (6,), ((11, 8), (9, 11), (11, 7)), 22),
    MatchSpec((3,), (9,), ((11, 6),), 21),
    MatchSpec((1,), (2,), ((11, 4),), 20, MatchStatus.DISPUTED),
    MatchSpec((5,), (7,), ((11, 2),), 19, MatchStatus.VOIDED),
)


@dataclass(frozen=True)
class SeededPlayer:
    """A seeded Player as the command prints it. ``player_code`` is None
    when the player deleted their Account, which deleted their seeded
    link: only a reset brings them back."""

    platform_player_id: str
    player_code: str | None
    name: str
    kind: PlayerKind
    email: str


@dataclass(frozen=True)
class SandboxSummary:
    """What the sandbox holds, read from the database."""

    created: bool
    client_id: str
    scopes: tuple[str, ...]
    redirect_uri: str
    linking_scopes: tuple[str, ...]
    card_origins: tuple[str, ...]
    organizer_code: str
    club_code: str
    event_code: str
    matches: int
    players: tuple[SeededPlayer, ...]


def _birth(age: int) -> tuple[int, int]:
    """A birth year and month that make a Player exactly ``age`` today,
    counted as ``apps.players.age.age_on`` counts (from the birth month's
    last day): the month before this one, ``age`` years back."""
    today = age_limit_date()
    if today.month == 1:
        return today.year - age - 1, 12
    return today.year - age, today.month - 1


def _account(email: str, password: str | None = None) -> "_User":
    """A new Account with a verified login address, as a confirmed signup
    leaves it. With no ``password`` its password is unusable, and no one
    signs in as it."""
    account = get_user_model().objects.create_user(email, password)
    EmailAddress.objects.create(user=account, email=email, verified=True, primary=True)
    return account


def _organizer(owner: "_User", moderator: "_User") -> Organizer:
    """A verified Organizer, out of its trial, that ``owner`` administers."""
    organizer = Organizer.objects.create(name=ORGANIZER_NAME)
    save_access_row(
        OrganizerMember(organizer=organizer, account=owner, role=MemberRole.ADMIN),
        actor=None,
    )
    # A verification request meets basic evidence when it names a Club
    # that granted the Organizer (#372).
    club = Club.objects.create(name=CLUB_NAME, city=CITY, region=REGION)
    ClubOrganizerGrant.objects.create(club=club, organizer=organizer)
    OrganizerVerificationRequest.objects.create(
        organizer=organizer,
        website="https://example.com/sandbox-league",
        event_links=["https://example.com/sandbox-league/events"],
        events_per_month=4,
        matches_per_month=60,
        submission_method=SubmissionMethod.OWN_INTEGRATION,
        note="The made-up league of the local partner sandbox.",
        attests_honest_results=True,
        attests_void_and_unverify=True,
        club_codes=[club.public_code],
    )
    verified = verify_organizer(
        organizer, actor=moderator, evidence_level=EvidenceLevel.BASIC
    )
    # Test setup: end the trial at once, as end_trial_for_test does.
    verified.trial_ended_at = timezone.now()
    verified.save(update_fields=["trial_ended_at"])
    return verified


def _application(
    owner: "_User", organizer: Organizer, moderator: "_User"
) -> PartnerApplication:
    """The sandbox application, approved as submitter, for direct
    submission (#561), and for Log in with OPEN (#597), still marked
    ``is_sandbox`` (test setup: no moderator review, ADR 0114)."""
    application = PartnerApplication(
        name=APPLICATION_NAME,
        client_id=SANDBOX_CLIENT_ID,
        client_secret=SANDBOX_CLIENT_SECRET,
        client_type=PartnerApplication.CLIENT_CONFIDENTIAL,
        authorization_grant_type=PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        user=owner,
        organizer=organizer,
        requested_scope_set=ScopeSet.SUBMITTER,
        redirect_uris=SANDBOX_REDIRECT_URI,
        card_origins=SANDBOX_CARD_ORIGIN,
    )
    application.save()
    application.approved_at = timezone.now()
    application.approved_by = moderator
    application.scope_set = ScopeSet.SUBMITTER
    application.save(update_fields=list(APPROVAL_FIELDS))
    # Direct submission after production approval, as a check constraint
    # requires.
    application.direct_approved_at = timezone.now()
    application.direct_approved_by = moderator
    application.save(update_fields=list(DIRECT_FIELDS))
    # Log in with OPEN after production approval too, as a check
    # constraint requires: one moderator, no pending first approval.
    application.linking_approved_at = timezone.now()
    application.linking_approved_by = moderator
    application.save(update_fields=list(LINKING_FIELDS))
    return application


def _player(spec: PlayerSpec) -> Player:
    birth_year, birth_month = _birth(spec.age)
    account = _account(spec.email, SANDBOX_PLAYER_PASSWORD)
    # As signup records them, so the API does not hold the Account for
    # agreements (ADR 0082).
    record_acceptance(account, current_versions(), timezone.now())
    player = create_player(
        account=account,
        first_name=spec.first_name,
        last_name=spec.last_name,
        birth_year=birth_year,
        birth_month=birth_month,
        gender_division=spec.gender_division,
        city=CITY,
        region=REGION,
    )
    return player


def _link_the_card_player(application: PartnerApplication, player: Player) -> None:
    """The one player's consent for the card (test setup, no consent page)."""
    now = timezone.now()
    LinkConsent.objects.create(
        account=player.account,
        application=application,
        scope=Scope.RATINGS_READ.value,
        first_granted_at=now,
        granted_at=now,
    )


def _link(
    owner: "_User", organizer: Organizer, spec: PlayerSpec, player: Player
) -> None:
    create_link(
        owner,
        organizer.pk,
        client_id=SANDBOX_CLIENT_ID,
        platform_player_id=spec.platform_player_id,
        player_code=player.public_code,
    )
    confirm_link(
        owner,
        organizer.pk,
        client_id=SANDBOX_CLIENT_ID,
        player_code=player.public_code,
        platform_player_id=spec.platform_player_id,
    )


def _matches(
    application: PartnerApplication, event: Event, players: list[Player]
) -> None:
    today = timezone.localdate()
    for number, spec in enumerate(SANDBOX_MATCHES, start=1):
        team_a = [players[index] for index in spec.team_a]
        team_b = [players[index] for index in spec.team_b]
        recorded = record_match(
            format=MatchFormat.SINGLES if len(team_a) == 1 else MatchFormat.DOUBLES,
            team_a=team_a,
            team_b=team_b,
            games=list(spec.games),
            played_on=today - timedelta(days=spec.days_ago),
            best_of=BestOf.ONE if len(spec.games) == 1 else BestOf.THREE,
            game_target=GameTarget.ELEVEN,
            scoring_type=ScoringType.SIDE_OUT,
            submitted_by_application=application,
            external_id=f"{EXTERNAL_ID_PREFIX}{number}",
            event=event,
        )
        match = recorded.match
        if not recorded.created or match.status != MatchStatus.CONFIRMED:
            raise RuntimeError("A sandbox match was not created confirmed.")
        if spec.then == MatchStatus.DISPUTED:
            dispute_match(match, actor=team_b[0].account)
        elif spec.then == MatchStatus.VOIDED:
            void_match(match, actor=application)


def _seed() -> None:
    today = timezone.localdate()
    moderator = _account(MODERATOR_EMAIL)
    moderator.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    owner = _account(OWNER_EMAIL)
    # A member acts for its Organizer only with MFA (ADR 0043). The secret
    # is thrown away: no one signs in as the owner.
    TOTP.activate(owner, generate_totp_secret())
    organizer = _organizer(owner, moderator)
    event = Event.objects.create(
        name=EVENT_NAME,
        kind=EventKind.LEAGUE,
        organizer=organizer,
        start_date=today - timedelta(days=60),
        end_date=today + timedelta(days=365),
    )
    application = _application(owner, organizer, moderator)
    # Test setup, as the Club's grant to the Organizer is: no Club admin.
    ClubApplicationGrant.objects.create(club=_club(organizer), application=application)
    players = []
    for spec in SANDBOX_PLAYERS:
        player = _player(spec)
        _link(owner, organizer, spec, player)
        if spec.platform_player_id == SANDBOX_CARD_PLAYER:
            _link_the_card_player(application, player)
        players.append(player)
    _matches(application, event, players)


def _club(organizer: Organizer) -> Club:
    return Club.objects.get(name=CLUB_NAME, organizer_grants__organizer=organizer)


def _summary(*, created: bool) -> SandboxSummary:
    application = PartnerApplication.objects.select_related("organizer").get(
        client_id=SANDBOX_CLIENT_ID
    )
    organizer = application.organizer
    if organizer is None:
        raise RuntimeError("The sandbox application has no Organizer.")
    event = Event.objects.get(organizer=organizer, name=EVENT_NAME)
    links = {
        link.platform_player_id: link.player
        # Only the seeded Organizer's links, superseded or not, name the
        # seeded players: a linked player's own link (``oauth_linked``)
        # may claim another seeded player's ID (#597).
        for link in PlatformPlayerLink.objects.filter(
            application=application,
            organizer=organizer,
            source=LinkSource.ORGANIZER_CONFIRMED,
        ).select_related("player")
    }
    return SandboxSummary(
        created=created,
        client_id=application.client_id,
        scopes=tuple(sorted(scope.value for scope in SCOPE_SETS[ScopeSet.SUBMITTER])),
        redirect_uri=application.redirect_uris,
        linking_scopes=(
            tuple(sorted(scope.value for scope in LINKING_SCOPES))
            if application.linking_approved_at is not None
            else ()
        ),
        card_origins=tuple(application.card_origin_list),
        organizer_code=organizer.public_code,
        club_code=_club(organizer).public_code,
        event_code=event.public_code,
        # The seeded matches only, so the partner's own submissions and
        # corrections (which keep the corrected match's external ID) never
        # change what a rerun prints.
        matches=Match.objects.filter(
            submitted_by_application=application,
            external_id__startswith=EXTERNAL_ID_PREFIX,
            corrects__isnull=True,
        ).count(),
        players=tuple(
            SeededPlayer(
                platform_player_id=spec.platform_player_id,
                player_code=(
                    links[spec.platform_player_id].public_code
                    if spec.platform_player_id in links
                    else None
                ),
                name=f"{spec.first_name} {spec.last_name}",
                kind=spec.kind,
                email=spec.email,
            )
            for spec in SANDBOX_PLAYERS
        ),
    )


def is_seeded() -> bool:
    return PartnerApplication.objects.filter(client_id=SANDBOX_CLIENT_ID).exists()


def seed() -> SandboxSummary:
    """Seed the sandbox once, and return what it holds.

    On a seeded database (the sandbox application exists) it writes
    nothing, except a full replay when none was ever stored (a first run
    that failed after its seed committed). Otherwise it writes the whole
    set in one transaction, so a failed run leaves nothing behind, then
    rebuilds every rating with a full replay (``recompute_ratings``)
    before it returns, so the ratings are there without a worker.
    """
    if is_seeded():
        # A first run that committed the seed but died before its replay
        # stored one: compute the ratings now.
        if not RatingReplay.objects.exists():
            recompute_ratings()
        return _summary(created=False)
    with transaction.atomic():
        _seed()
    recompute_ratings()
    return _summary(created=True)
