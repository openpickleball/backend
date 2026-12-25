"""The interim platform player ID links (#82): create, confirm, remove,
the resolver for the open submission format, partner sharing, the data
export, and Account deletion. Made-up data only."""

import json
from datetime import date
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.exports.builder import build_export
from apps.matches.models import Match, MatchFormat
from apps.matches.services import MatchValidationError
from apps.matches.submission_format import (
    UNMAPPED_PLAYER_MESSAGE,
    MatchSubmissionIn,
    record_submission,
    resolve_submission,
)
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approve,
)
from apps.platform_links import services
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup, member_of
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _create(s: Setup, **overrides: Any) -> PlatformPlayerLink:
    values: dict[str, Any] = {
        "client_id": s.application.client_id,
        "platform_player_id": PLATFORM_ID,
        "player_code": s.player.public_code,
    }
    values.update(overrides)
    actor = values.pop("actor", s.member)
    organizer_id = values.pop("organizer_id", s.organizer.pk)
    return services.create_link(actor, organizer_id, **values)


def _confirm(s: Setup, player: Player | None = None) -> PlatformPlayerLink:
    target = player or s.player
    stored = (
        PlatformPlayerLink.objects.filter(organizer=s.organizer, player=target)
        .values_list("platform_player_id", flat=True)
        .first()
    )
    return services.confirm_link(
        s.member,
        s.organizer.pk,
        client_id=s.application.client_id,
        player_code=target.public_code,
        platform_player_id=stored or PLATFORM_ID,
    )


def _events(action: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _no_platform_id(event: AuditEvent) -> None:
    text = json.dumps([event.before, event.after, event.reason])
    assert PLATFORM_ID not in text


# --- create ---


def test_create_makes_an_unconfirmed_link_and_records_no_id(setup: Setup) -> None:
    link = _create(setup)

    assert link.source == LinkSource.ORGANIZER_CONFIRMED
    assert link.organizer_id == setup.organizer.pk
    assert link.confirmed_at is None
    assert link.confirmed_by is None
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_CREATE)
    assert event.actor_user_id == setup.member.pk
    assert event.target_object_id == str(setup.player.pk)
    assert event.after == {
        "application": setup.application.client_id,
        "organizer": setup.organizer.public_code,
        "source": "organizer_confirmed",
        "confirmed": False,
    }
    _no_platform_id(event)


def test_str_never_holds_the_platform_id(setup: Setup) -> None:
    assert PLATFORM_ID not in str(_create(setup))


def test_an_owned_application_may_be_linked(setup: Setup) -> None:
    owned = PartnerApplicationFactory.create(organizer=setup.organizer)

    link = _create(setup, client_id=owned.client_id)

    assert link.application_id == owned.pk


def test_a_non_member_is_refused_before_anything_is_read(setup: Setup) -> None:
    with pytest.raises(services.NotFound):
        _create(setup, actor=UserFactory.create(), client_id="unknown")
    assert not PlatformPlayerLink.objects.exists()


def test_an_unverified_organizer_cannot_link(setup: Setup) -> None:
    organizer = OrganizerFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=setup.application
    )
    with pytest.raises(services.NotFound):
        _create(setup, actor=member_of(organizer), organizer_id=organizer.pk)


def test_a_member_without_mfa_cannot_link(setup: Setup) -> None:
    Authenticator.objects.filter(user_id=setup.member.pk).delete()
    with pytest.raises(services.NotFound):
        _create(setup)


def test_an_application_the_organizer_does_not_act_for_is_unknown(
    setup: Setup,
) -> None:
    other = PartnerApplicationFactory.create()
    with pytest.raises(services.UnknownApplication) as caught:
        _create(setup, client_id=other.client_id)
    assert other.client_id not in str(caught.value)


@pytest.mark.parametrize("code", ["P-0000-0000", "not a code"])
def test_an_unknown_player_is_refused(setup: Setup, code: str) -> None:
    with pytest.raises(services.UnknownPlayer) as caught:
        _create(setup, player_code=code)
    assert code not in str(caught.value)


def test_a_player_whose_account_is_inactive_is_unknown(setup: Setup) -> None:
    type(setup.player.account).objects.filter(pk=setup.player.account_id).update(
        is_active=False
    )
    with pytest.raises(services.UnknownPlayer):
        _create(setup)


def test_one_platform_id_and_one_player_per_application_and_organizer(
    setup: Setup,
) -> None:
    _create(setup)
    other_player = PlayerFactory.create()

    with pytest.raises(services.Conflict) as same_id:
        _create(setup, player_code=other_player.public_code)
    with pytest.raises(services.Conflict):
        _create(setup, platform_player_id="made-up-other-1")
    assert PLATFORM_ID not in str(same_id.value)
    assert PlatformPlayerLink.objects.count() == 1


def _second_organizer(setup: Setup) -> tuple[Any, Any]:
    second = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=second, application=setup.application
    )
    return second, member_of(second)


def test_organizers_sharing_an_application_link_independently(setup: Setup) -> None:
    """Decision on #82: organizer-confirmed links are unique per
    application and Organizer, so one Organizer cannot claim an ID or a
    Player for the others, and a 409 tells nothing about other Organizers."""
    _create(setup)
    second, second_member = _second_organizer(setup)
    other_player = PlayerFactory.create()

    _create(setup, actor=second_member, organizer_id=second.pk)
    _create(
        setup,
        actor=second_member,
        organizer_id=second.pk,
        platform_player_id="made-up-other-2",
        player_code=other_player.public_code,
    )
    with pytest.raises(services.Conflict):
        _create(
            setup,
            actor=second_member,
            organizer_id=second.pk,
            player_code=other_player.public_code,
        )

    assert PlatformPlayerLink.objects.filter(organizer=second).count() == 2


def test_each_organizer_resolves_only_its_own_link(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    second, second_member = _second_organizer(setup)
    other_player = PlayerFactory.create()
    services.create_link(
        second_member,
        second.pk,
        client_id=setup.application.client_id,
        platform_player_id=PLATFORM_ID,
        player_code=other_player.public_code,
    )
    services.confirm_link(
        second_member,
        second.pk,
        client_id=setup.application.client_id,
        player_code=other_player.public_code,
        platform_player_id=PLATFORM_ID,
    )

    resolve = services.platform_player_resolver(setup.application)

    assert resolve(setup.organizer.pk, PLATFORM_ID) == setup.player
    assert resolve(second.pk, PLATFORM_ID) == other_player


def test_oauth_links_stay_unique_per_application(setup: Setup) -> None:
    """#75 writes ``oauth_linked`` links: one per application and ID, and
    one per application and Player, whatever the Organizer."""
    PlatformPlayerLink.objects.create(
        application=setup.application,
        platform_player_id=PLATFORM_ID,
        player=setup.player,
        source=LinkSource.OAUTH_LINKED,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        PlatformPlayerLink.objects.create(
            application=setup.application,
            platform_player_id=PLATFORM_ID,
            player=PlayerFactory.create(),
            source=LinkSource.OAUTH_LINKED,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        PlatformPlayerLink.objects.create(
            application=setup.application,
            platform_player_id="made-up-other-3",
            player=setup.player,
            source=LinkSource.OAUTH_LINKED,
        )


def test_another_application_may_link_the_same_player(setup: Setup) -> None:
    _create(setup)
    other = PartnerApplicationFactory.create(organizer=setup.organizer)

    _create(setup, client_id=other.client_id)

    assert PlatformPlayerLink.objects.count() == 2


# --- confirm ---


def test_confirm_sets_who_and_when_and_records_it(setup: Setup) -> None:
    _create(setup)

    link = _confirm(setup)

    assert link.confirmed_by_id == setup.member.pk
    assert link.confirmed_at is not None
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_CONFIRM)
    assert event.before is not None
    assert event.before["confirmed"] is False
    assert event.after is not None
    assert event.after["confirmed"] is True
    _no_platform_id(event)


def test_confirming_twice_records_once(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    _confirm(setup)

    assert len(_events(AuditAction.PLATFORM_PLAYER_LINK_CONFIRM)) == 1


def test_another_organizer_cannot_confirm_a_link(setup: Setup) -> None:
    _create(setup)
    second = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=second, application=setup.application
    )

    with pytest.raises(services.NotFound):
        services.confirm_link(
            member_of(second),
            second.pk,
            client_id=setup.application.client_id,
            player_code=setup.player.public_code,
            platform_player_id=PLATFORM_ID,
        )


def test_confirm_needs_the_organizer_still_verified(setup: Setup) -> None:
    _create(setup)
    verifier = UserFactory.create()
    verifier.user_permissions.add(Permission.objects.get(codename="verify_organizer"))
    unverify_organizer(setup.organizer, actor=verifier)

    with pytest.raises(services.NotFound):
        _confirm(setup)


def test_confirm_needs_the_grant_still_in_place(setup: Setup) -> None:
    _create(setup)
    setup.application.organizer_grants.all().delete()

    with pytest.raises(services.NotFound):
        _confirm(setup)


def test_confirm_of_an_inactive_players_link_is_not_found(setup: Setup) -> None:
    _create(setup)
    type(setup.player.account).objects.filter(pk=setup.player.account_id).update(
        is_active=False
    )
    with pytest.raises(services.NotFound):
        _confirm(setup)


# --- remove ---


def _played_match(s: Setup) -> Match:
    """A match ``s.player`` played through a confirmed link."""
    approve(s.application)
    _create(s)
    _confirm(s)
    event = EventFactory.create(organizer=s.organizer)
    opponent = PlayerFactory.create()
    submission = MatchSubmissionIn.model_validate(
        {
            "external_id": "made-up-match-1",
            "event": event.public_code,
            "played_on": date.today().isoformat(),
            "format": MatchFormat.SINGLES,
            "team_a": [{"platform_player_id": PLATFORM_ID}],
            "team_b": [{"code": opponent.public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
        }
    )
    resolved = resolve_submission(
        submission,
        resolve_platform_player=services.platform_player_resolver(s.application),
    )
    with transaction.atomic():
        recorded = record_submission(
            submission, resolved, submitted_by_application=s.application
        )
    return recorded.match


def test_remove_records_the_removal_and_leaves_past_matches(setup: Setup) -> None:
    match = _played_match(setup)
    before = list(match.participants.values_list("player_id", flat=True))

    services.remove_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
    )

    assert not PlatformPlayerLink.objects.exists()
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_REMOVE)
    assert event.before is not None
    assert event.before["confirmed"] is True
    assert event.after is None
    _no_platform_id(event)
    match.refresh_from_db()
    assert list(match.participants.values_list("player_id", flat=True)) == before
    assert setup.player.pk in before


def test_a_member_of_an_unverified_organizer_may_remove(setup: Setup) -> None:
    _create(setup)
    verifier = UserFactory.create()
    verifier.user_permissions.add(Permission.objects.get(codename="verify_organizer"))
    unverify_organizer(setup.organizer, actor=verifier)

    services.remove_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
    )

    assert not PlatformPlayerLink.objects.exists()


def test_a_non_member_cannot_remove(setup: Setup) -> None:
    _create(setup)
    with pytest.raises(services.NotFound):
        services.remove_link(
            UserFactory.create(),
            setup.organizer.pk,
            client_id=setup.application.client_id,
            player_code=setup.player.public_code,
        )
    assert PlatformPlayerLink.objects.exists()


# --- the resolver ---


def _resolve(s: Setup, organizer_id: int | None = None) -> Player | None:
    resolver = services.platform_player_resolver(s.application)
    return resolver(organizer_id or s.organizer.pk, PLATFORM_ID)


def test_an_unconfirmed_link_resolves_nothing(setup: Setup) -> None:
    _create(setup)
    assert _resolve(setup) is None


def test_a_confirmed_link_resolves_its_player(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    assert _resolve(setup) == setup.player


def test_a_link_resolves_only_for_its_own_organizer(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    second = verified_organizer()
    assert _resolve(setup, organizer_id=second.pk) is None


def test_a_link_resolves_only_for_its_application(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    other = PartnerApplicationFactory.create(organizer=setup.organizer)
    resolver = services.platform_player_resolver(other)
    assert resolver(setup.organizer.pk, PLATFORM_ID) is None


def test_a_link_to_an_inactive_account_resolves_nothing(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    type(setup.player.account).objects.filter(pk=setup.player.account_id).update(
        is_active=False
    )
    assert _resolve(setup) is None


def test_an_unconfirmed_link_cannot_submit_a_match(setup: Setup) -> None:
    _create(setup)
    event = EventFactory.create(organizer=setup.organizer)
    submission = MatchSubmissionIn.model_validate(
        {
            "external_id": "made-up-match-2",
            "event": event.public_code,
            "played_on": date.today().isoformat(),
            "format": MatchFormat.SINGLES,
            "team_a": [{"code": PlayerFactory.create().public_code}],
            "team_b": [{"platform_player_id": PLATFORM_ID}],
            "games": [{"team_a": 11, "team_b": 7}],
        }
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(
            submission,
            resolve_platform_player=services.platform_player_resolver(
                setup.application
            ),
        )

    (issue,) = caught.value.issues
    # The failing reference is named by its field path, never by its
    # value: no validation message repeats a submitted value.
    assert (issue.field, issue.code, issue.message) == (
        "team_b.0",
        "unmapped_player",
        UNMAPPED_PLAYER_MESSAGE,
    )
    assert PLATFORM_ID not in issue.message


def test_a_confirmed_link_submits_a_match(setup: Setup) -> None:
    match = _played_match(setup)
    assert match.participants.filter(player=setup.player).exists()


def test_a_removed_link_no_longer_resolves(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    services.remove_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
    )
    assert _resolve(setup) is None


# --- partner sharing ---


def test_shared_ids_name_minors_and_leave_out_removed_births(setup: Setup) -> None:
    minor = PlayerFactory.create(minor=True)
    removed = PlayerFactory.create()
    adult_link = _create(setup)
    _confirm(setup)
    minor_link = _create(
        setup, platform_player_id="made-up-minor-1", player_code=minor.public_code
    )
    _confirm(setup, minor)
    _create(
        setup, platform_player_id="made-up-removed-1", player_code=removed.public_code
    )
    _confirm(setup, removed)
    Player.objects.filter(pk=removed.pk).update(birth_year=None, birth_month=None)
    unconfirmed = PlayerFactory.create()
    _create(
        setup,
        platform_player_id="made-up-unconfirmed-1",
        player_code=unconfirmed.public_code,
    )

    shared = services.shared_platform_player_ids(
        setup.application,
        setup.organizer.pk,
        [setup.player, minor, removed, unconfirmed],
    )

    # A player aged 13 to 17 is shared like an adult (ADR 0123).
    assert shared == {
        setup.player.pk: adult_link.platform_player_id,
        minor.pk: minor_link.platform_player_id,
    }


def test_shared_ids_for_no_players_is_empty(setup: Setup) -> None:
    assert (
        services.shared_platform_player_ids(setup.application, setup.organizer.pk, [])
        == {}
    )


def test_shared_ids_are_the_organizers_own(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    second, second_member = _second_organizer(setup)
    services.create_link(
        second_member,
        second.pk,
        client_id=setup.application.client_id,
        platform_player_id="made-up-other-4",
        player_code=setup.player.public_code,
    )
    services.confirm_link(
        second_member,
        second.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
        platform_player_id="made-up-other-4",
    )

    first = services.shared_platform_player_ids(
        setup.application, setup.organizer.pk, [setup.player]
    )
    other = services.shared_platform_player_ids(
        setup.application, second.pk, [setup.player]
    )

    assert first == {setup.player.pk: PLATFORM_ID}
    assert other == {setup.player.pk: "made-up-other-4"}
    both = services.shared_platform_player_ids_by_organizer(
        setup.application,
        {setup.organizer.pk: [setup.player], second.pk: [setup.player]},
    )
    assert both == {
        (setup.organizer.pk, setup.player.pk): PLATFORM_ID,
        (second.pk, setup.player.pk): "made-up-other-4",
    }


def test_the_batched_read_keeps_each_organizers_players_apart(
    setup: Setup,
) -> None:
    _create(setup)
    _confirm(setup)
    second, _ = _second_organizer(setup)
    other_player = PlayerFactory.create()

    # The first Organizer's link counts only where its Player is listed
    # under it, never under another Organizer on the same page.
    shared = services.shared_platform_player_ids_by_organizer(
        setup.application,
        {setup.organizer.pk: [other_player], second.pk: [setup.player]},
    )

    assert shared == {}
    assert services.shared_platform_player_ids_by_organizer(setup.application, {}) == {}


# --- data export and Account deletion ---


def test_the_export_lists_the_players_links(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)

    export = build_export(setup.player.account)

    (row,) = export.platform_player_links
    assert row.application == setup.application.client_id
    assert row.platform_player_id == PLATFORM_ID
    assert row.organizer == setup.organizer.public_code
    assert row.confirmed_at is not None
    dumped = export.model_dump(mode="json")["platform_player_links"][0]
    assert "confirmed_by" not in dumped
    actions = {event.action for event in export.audit_events}
    assert {"platform_player_link.create", "platform_player_link.confirm"} <= actions


def test_an_export_without_a_player_has_no_links(setup: Setup) -> None:
    assert build_export(UserFactory.create()).platform_player_links == []


def test_account_deletion_deletes_the_players_links(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)

    with transaction.atomic():
        delete_account(setup.player.account, actor=setup.player.account)

    assert not PlatformPlayerLink.objects.exists()


def test_deleting_the_confirming_members_account_keeps_the_link(
    setup: Setup,
) -> None:
    _create(setup)
    _confirm(setup)

    with transaction.atomic():
        delete_account(setup.member, actor=setup.member)

    assert PlatformPlayerLink.objects.filter(confirmed_by_id=setup.member.pk).exists()


# --- reuse for Log in with OPEN (#75) ---


def test_an_oauth_linked_link_fits_the_model_and_stays_out_of_organizer_paths(
    setup: Setup,
) -> None:
    """#75 reuses the model: a player's own link has no Organizer. No
    Organizer lists, confirms, or removes it, but it resolves for every
    Organizer (the player's own link wins, owner's decision on #75); the
    export lists it and Account deletion deletes it."""
    link = PlatformPlayerLink.objects.create(
        application=setup.application,
        platform_player_id=PLATFORM_ID,
        player=setup.player,
        source=LinkSource.OAUTH_LINKED,
        organizer=None,
        confirmed_by=setup.player.account,
        confirmed_at=timezone.now(),
    )

    assert services.list_links(setup.member, setup.organizer.pk) == []
    assert _resolve(setup) == setup.player
    with pytest.raises(services.NotFound):
        services.remove_link(
            setup.member,
            setup.organizer.pk,
            client_id=setup.application.client_id,
            player_code=setup.player.public_code,
        )
    (row,) = build_export(setup.player.account).platform_player_links
    assert (row.source, row.organizer) == ("oauth_linked", None)
    with transaction.atomic():
        delete_account(setup.player.account, actor=setup.player.account)
    assert not PlatformPlayerLink.objects.filter(pk=link.pk).exists()


def test_an_organizer_confirmed_link_needs_an_organizer(setup: Setup) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        PlatformPlayerLink.objects.create(
            application=setup.application,
            platform_player_id=PLATFORM_ID,
            player=setup.player,
            source=LinkSource.ORGANIZER_CONFIRMED,
            organizer=None,
        )


def test_an_id_with_no_link_at_all_fails_by_its_field_path(setup: Setup) -> None:
    event = EventFactory.create(organizer=setup.organizer)
    submission = MatchSubmissionIn.model_validate(
        {
            "external_id": "made-up-match-3",
            "event": event.public_code,
            "played_on": date.today().isoformat(),
            "format": MatchFormat.SINGLES,
            "team_a": [{"platform_player_id": "made-up-never-linked"}],
            "team_b": [{"code": PlayerFactory.create().public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
        }
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(
            submission,
            resolve_platform_player=services.platform_player_resolver(
                setup.application
            ),
        )

    assert [(i.field, i.code) for i in caught.value.issues] == [
        ("team_a.0", "unmapped_player")
    ]


def test_a_link_never_resolves_in_another_organizers_event(setup: Setup) -> None:
    """The resolver is called with the submitted Event's Organizer, so a
    confirmed link of one Organizer on a shared application cannot name a
    player in an Event of another Organizer on it (ADR 0083)."""
    _create(setup)
    _confirm(setup)
    second, _ = _second_organizer(setup)
    resolver = services.platform_player_resolver(setup.application)

    def submission(event_code: str) -> MatchSubmissionIn:
        return MatchSubmissionIn.model_validate(
            {
                "external_id": "made-up-match-9",
                "event": event_code,
                "played_on": date.today().isoformat(),
                "format": MatchFormat.SINGLES,
                "team_a": [{"platform_player_id": PLATFORM_ID}],
                "team_b": [{"code": PlayerFactory.create().public_code}],
                "games": [{"team_a": 11, "team_b": 7}],
            }
        )

    own = EventFactory.create(organizer=setup.organizer)
    other = EventFactory.create(organizer=second)

    resolved = resolve_submission(
        submission(own.public_code), resolve_platform_player=resolver
    )
    assert resolved.team_a == (setup.player,)
    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(
            submission(other.public_code), resolve_platform_player=resolver
        )
    assert [(i.field, i.code) for i in caught.value.issues] == [
        ("team_a.0", "unmapped_player")
    ]


def test_another_insert_failure_never_repeats_the_platform_id(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_: Any) -> None:
        raise IntegrityError(f"Failing row contains ({PLATFORM_ID}).")

    monkeypatch.setattr(PlatformPlayerLink.objects, "create", fail)

    with pytest.raises(services.LinkWriteFailed) as caught:
        _create(setup)

    assert PLATFORM_ID not in str(caught.value)
    assert caught.value.__suppress_context__


def test_confirm_refuses_a_link_with_another_platform_id(setup: Setup) -> None:
    """A link removed and made again with another ID between the member's
    check and the confirm is not confirmed."""
    _create(setup)
    services.remove_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
    )
    _create(setup, platform_player_id="made-up-other-5")

    with pytest.raises(services.NotFound):
        services.confirm_link(
            setup.member,
            setup.organizer.pk,
            client_id=setup.application.client_id,
            player_code=setup.player.public_code,
            platform_player_id=PLATFORM_ID,
        )
    assert not PlatformPlayerLink.objects.filter(confirmed_at__isnull=False).exists()


# --- players for platform player IDs (#83) ---


def test_players_for_ids_finds_a_confirmed_link(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)

    found = services.players_for_platform_player_ids(
        setup.application, setup.organizer.pk, [PLATFORM_ID, "made-up-unknown-1"]
    )

    assert found == {PLATFORM_ID: setup.player}


def test_players_for_ids_skips_an_unconfirmed_link(setup: Setup) -> None:
    _create(setup)

    assert (
        services.players_for_platform_player_ids(
            setup.application, setup.organizer.pk, [PLATFORM_ID]
        )
        == {}
    )


def test_players_for_ids_reads_only_the_organizers_own_links(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    second, _ = _second_organizer(setup)

    assert (
        services.players_for_platform_player_ids(
            setup.application, second.pk, [PLATFORM_ID]
        )
        == {}
    )


def test_players_for_ids_reads_only_the_applications_own_links(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    other = PartnerApplicationFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=setup.organizer, application=other
    )

    assert (
        services.players_for_platform_player_ids(
            other, setup.organizer.pk, [PLATFORM_ID]
        )
        == {}
    )


def test_players_for_ids_skips_an_inactive_account(setup: Setup) -> None:
    _create(setup)
    _confirm(setup)
    setup.player.account.is_active = False
    setup.player.account.save(update_fields=["is_active"])

    assert (
        services.players_for_platform_player_ids(
            setup.application, setup.organizer.pk, [PLATFORM_ID]
        )
        == {}
    )


def test_players_for_ids_loads_what_the_sharing_rule_reads_in_one_query(
    setup: Setup, django_assert_num_queries: Any
) -> None:
    _create(setup)
    _confirm(setup)

    with django_assert_num_queries(1):
        found = services.players_for_platform_player_ids(
            setup.application, setup.organizer.pk, [PLATFORM_ID]
        )
        player = found[PLATFORM_ID]
        assert player.account.is_active
        assert ratings_shared_with_partners(player)


def test_players_for_no_ids_runs_no_query(
    setup: Setup, django_assert_num_queries: Any
) -> None:
    with django_assert_num_queries(0):
        assert (
            services.players_for_platform_player_ids(
                setup.application, setup.organizer.pk, []
            )
            == {}
        )
