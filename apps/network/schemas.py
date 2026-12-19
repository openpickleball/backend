"""What the public network stats return (#580, ADR 0143)."""

from datetime import date, datetime

from ninja import Field, Schema


class NetworkCountOut(Schema):
    """One count across all of OPEN, never exact."""

    count: int | None = Field(
        description=(
            "The count, rounded down to the nearest 10, so 19 is 10. null when "
            "it is under 10, zero included."
        )
    )
    below_threshold: bool = Field(
        description=(
            'true when the count is under 10 and so is null: show "fewer than '
            '10". It does not say whether the count is zero.'
        )
    )


class NetworkStatusOut(Schema):
    """Network stats for all of OPEN.

    No breakdown by region, club, age, or gender division, and no name or
    OPEN Code.
    """

    generated_at: datetime = Field(
        description="When OPEN counted. It counts about every 15 minutes."
    )
    demonstration: bool = Field(
        description="true while OPEN ratings are demonstration ratings."
    )
    matches_total: NetworkCountOut = Field(
        description=(
            "Matches that count toward ratings: confirmed, and not disputed, "
            "voided, or held as a possible duplicate."
        )
    )
    matches_last_30_days: NetworkCountOut = Field(
        description=(
            "The matches in matches_total played in the last 30 days (UTC dates)."
        )
    )
    players_rated_singles: NetworkCountOut = Field(
        description=(
            "Players with a singles rating, provisional ones included, whose account "
            "is active."
        )
    )
    players_rated_doubles: NetworkCountOut = Field(
        description=(
            "Players with a doubles rating, provisional ones included, whose account "
            "is active."
        )
    )
    organizers_active_last_30_days: NetworkCountOut = Field(
        description=(
            "Verified organizers of an event with a counted match played in the "
            "last 30 days."
        )
    )
    events_active_last_30_days: NetworkCountOut = Field(
        description="Events with a counted match played in the last 30 days."
    )
    partner_applications_approved: NetworkCountOut = Field(
        description="Partner applications approved for production now."
    )
    last_replay_as_of: date | None = Field(
        description=(
            "The as-of date of the last replay of the match ledger. null when "
            "there has been none."
        )
    )
    last_replay_config_version: str | None = Field(
        description="The config version of the last replay."
    )
    last_replay_config_fingerprint: str | None = Field(
        description="The fingerprint of the last replay's config."
    )
