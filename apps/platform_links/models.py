"""The platform player ID link (#82, #75).

A ``PlatformPlayerLink`` says which OPEN Player a Partner Application's
own player ID names. An Organizer's member makes and confirms an
``organizer_confirmed`` link (#82); the player's own Log in with OPEN
token makes an ``oauth_linked`` one, confirmed at once (#75), which
supersedes an Organizer's link of that ID to another Player. Change one
only through ``apps.platform_links.services``, the one module the rest
of the code uses.

The platform player ID is identifying personal data (ADR 0009): no Audit
Event, log line, error message, or ``__str__`` holds it.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models import Q

# The submission format's limit for a platform player ID (#80).
from apps.matches.submission_format import PLATFORM_PLAYER_ID_MAX


class LinkSource(models.TextChoices):
    """How a link was made."""

    # A member of a verified Organizer confirmed it (#82).
    ORGANIZER_CONFIRMED = "organizer_confirmed", "Confirmed by an organizer"
    # The player linked their own Account through Log in with OPEN (#75).
    OAUTH_LINKED = "oauth_linked", "Linked by the player"


class PlatformPlayerLink(models.Model):
    """One Partner Application's player ID for one Player.

    An ``organizer_confirmed`` link names the Organizer whose member made
    it, and is unique per application, Organizer, and platform player ID,
    and per application, Organizer, and Player: each Organizer that uses
    an application keeps its own links (decision on #82). An
    ``oauth_linked`` link (#75) is unique per application and platform
    player ID, and per application and Player. A link counts only once
    ``confirmed_at`` is set, and an ``organizer_confirmed`` link only
    while ``superseded_at`` is not set.
    """

    # PROTECT on every link: a link is removed only through the services,
    # which record the removal, or by Account deletion, which deletes the
    # Player's links first.
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        on_delete=models.PROTECT,
        related_name="platform_player_links",
    )
    platform_player_id = models.CharField(max_length=PLATFORM_PLAYER_ID_MAX)
    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="platform_links",
    )
    source = models.CharField(max_length=32, choices=LinkSource.choices)
    organizer = models.ForeignKey(
        "clubs.Organizer",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="platform_player_links",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # Set when a player's own ``oauth_linked`` link names the same
    # application and platform player ID for another Player (#75): the
    # player-proven link wins, and this one is kept, flagged, and never
    # resolves again. Only on an ``organizer_confirmed`` link.
    superseded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["application", "organizer", "platform_player_id"],
                condition=Q(source=LinkSource.ORGANIZER_CONFIRMED),
                name="platform_link_organizer_unique_platform_id",
            ),
            models.UniqueConstraint(
                fields=["application", "organizer", "player"],
                condition=Q(source=LinkSource.ORGANIZER_CONFIRMED),
                name="platform_link_organizer_unique_player",
            ),
            models.UniqueConstraint(
                fields=["application", "platform_player_id"],
                condition=Q(source=LinkSource.OAUTH_LINKED),
                name="platform_link_oauth_unique_platform_id",
            ),
            models.UniqueConstraint(
                fields=["application", "player"],
                condition=Q(source=LinkSource.OAUTH_LINKED),
                name="platform_link_oauth_unique_player",
            ),
            models.CheckConstraint(
                condition=Q(source__in=LinkSource.values),
                name="platform_link_source_valid",
            ),
            models.CheckConstraint(
                condition=~Q(source=LinkSource.ORGANIZER_CONFIRMED)
                | Q(organizer__isnull=False),
                name="platform_link_organizer_confirmed_has_organizer",
            ),
            models.CheckConstraint(
                condition=Q(confirmed_at__isnull=True, confirmed_by__isnull=True)
                | Q(confirmed_at__isnull=False, confirmed_by__isnull=False),
                name="platform_link_confirmed_together",
            ),
            models.CheckConstraint(
                condition=~Q(platform_player_id=""),
                name="platform_link_platform_id_not_empty",
            ),
            models.CheckConstraint(
                condition=Q(superseded_at__isnull=True)
                | Q(source=LinkSource.ORGANIZER_CONFIRMED),
                name="platform_link_superseded_only_organizer",
            ),
        ]

    def __str__(self) -> str:
        # Never the platform player ID (ADR 0009).
        return f"Platform player link {self.pk}"
