"""Schemas of the personal insights operations (``apps.insights.api``)."""

from datetime import date

from ninja import Schema
from pydantic import Field

from apps.insights.personal import ACTIVITY_MAX_DAYS


class ActivityQuery(Schema):
    """The dates to count matches on, both included."""

    start_date: date | None = Field(
        None,
        description="The first day to count. Left out, the range is the "
        f"{ACTIVITY_MAX_DAYS} days up to end_date.",
    )
    end_date: date | None = Field(
        None,
        description="The last day to count. Left out, it is the latest date "
        "it is now anywhere on Earth, which can be a day ahead of yours.",
    )


class ActivityDayOut(Schema):
    """One day you played, and how many matches."""

    played_on: date = Field(
        description="The date played, as recorded with the matches."
    )
    matches_played: int = Field(
        ge=1, description="Your matches that day that count toward ratings."
    )


class ActivityOut(Schema):
    """Your matches per day in a range of dates."""

    start_date: date = Field(description="The first day counted.")
    end_date: date = Field(description="The last day counted.")
    days: list[ActivityDayOut] = Field(
        description="The days you played, oldest first. A day with no match "
        "that counts is left out."
    )
