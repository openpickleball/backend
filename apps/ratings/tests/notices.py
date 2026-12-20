"""Helpers for the Rating Notice tests (#58). Made-up data only.

``verified_player`` makes a player whose login address is verified, the
only kind a rating change email goes to. ``replayed`` applies one replay
change through ``apply_rating()``, as the replay does. ``run_notices``
runs the sender and the on_commit callbacks it registered, so the emails
reach ``mail.outbox``.
"""

from typing import Any

from allauth.account.models import EmailAddress
from django.test import TestCase

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import notices
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.services import apply_rating, record_replay
from apps.ratings.tests.factories import rating_summary, replay_provenance


def verified_player(**kwargs: Any) -> Player:
    """A player whose Account's login address is verified."""
    player: Player = PlayerFactory.create(**kwargs)
    EmailAddress.objects.create(
        user=player.account, email=player.account.email, verified=True, primary=True
    )
    return player


def replayed(
    player: Player,
    rating: float,
    *,
    matches_played: int,
    rating_format: str = RatingFormat.DOUBLES.value,
    provenance: dict[str, Any] | None = None,
    spec_version: str | None = None,
    **summary: Any,
) -> RatingHistory:
    """Apply ``rating`` as a replay change and return its history row."""
    replay = record_replay(
        replay_provenance(**(provenance or {})), spec_version=spec_version
    )
    history = apply_rating(
        player=player,
        summary=rating_summary(
            player,
            rating=rating,
            matches_played=matches_played,
            rating_format=rating_format,
            calculated_as_of=replay.as_of,
            config_version=replay.config_version,
            params_version=replay.params_version,
            parameter_fingerprint=replay.parameter_fingerprint,
            **summary,
        ),
        kind=RatingChangeKind.REPLAY,
        replay=replay,
    )
    assert history is not None
    return history


def run_notices() -> notices.RatingNoticeRun:
    """Run the sender once, with its on_commit callbacks."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        return notices.send_rating_notices()
