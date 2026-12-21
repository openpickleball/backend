"""Schemas of the insights operations (``apps.insights.api``)."""

from datetime import date
from typing import Literal

from ninja import Schema
from pydantic import Field

from apps.insights.personal import ACTIVITY_MAX_DAYS
from apps.insights.published_predictions import SMALL_GROUP_MATCHES
from apps.matches.models import MatchFormat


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


class PredictionGroupOut(Schema):
    """The matches the engine gave a similar chance, and how they turned out.

    Every chance and rate is a fraction from 0 to 1, as published.
    """

    chance_from: float = Field(
        ge=0, le=1, description="The lower edge of the group's predicted chances."
    )
    chance_to: float = Field(
        ge=0, le=1, description="The upper edge of the group's predicted chances."
    )
    predicted_chance: float = Field(
        ge=0,
        le=1,
        description="The mean chance of winning the engine gave, for one team in "
        "each match.",
    )
    win_rate: float = Field(
        ge=0,
        le=1,
        description="How often that team won: the share of the group's matches, "
        "each counted once, from 0 to 1.",
    )
    win_rate_low: float = Field(
        ge=0, le=1, description="The low end of the win rate's 95% range."
    )
    win_rate_high: float = Field(
        ge=0, le=1, description="The high end of the win rate's 95% range."
    )
    matches_count: int = Field(ge=1, description="How many matches are in the group.")
    small: bool = Field(
        description=f"True when the group has fewer than {SMALL_GROUP_MATCHES} "
        "matches, so its win rate says little. Show this with the group."
    )


class PredictionResultsOut(Schema):
    """How the engine's predictions turned out in the published evaluation."""

    demonstration: Literal[True] = Field(
        description="Always true: the rating engine is a demonstration package."
    )
    matches_count: int = Field(description="How many matches the results cover.")
    clubs_count: int = Field(description="How many clubs the matches come from.")
    format: MatchFormat = Field(description="The only match format the results cover.")
    production_configuration: bool = Field(
        description="Whether the results are for the engine settings OPEN uses now."
    )
    limits: list[str] = Field(
        description="What the results do not show, in short plain sentences. "
        "Show them with the results."
    )
    report_url: str = Field(description="The published report the table is from.")
    method_url: str = Field(description="How the evaluation was done.")
    small_group_matches: int = Field(
        description="A group with fewer matches than this is marked small."
    )
    groups: list[PredictionGroupOut] = Field(
        description="The published table, lowest predicted chance first."
    )
