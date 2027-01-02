"""The rating operations in the OpenAPI document (issues #53, #359, #56, #174).

The rating lookup, the peak ratings, the rating history, the stats, the
partner records, and the head-to-head record have explicit
operation ids, need sign-in, and document their 200, 401, 403, 404, 422, 429,
and 503 answers. Every rating schema requires a non-null reliability next to
the rating and a ``demonstration``, and the descriptions say why. It is always
true in the first-party answers and a plain boolean in the partner contract's
(#916). Made-up data only.
"""

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from django.test import Client

LOOKUP = "/api/v1/players/{code}/ratings"
HISTORY = "/api/v1/players/{code}/rating-history"
PEAKS = "/api/v1/players/{code}/peak-ratings"
STATS = "/api/v1/players/{code}/stats"
PARTNERS = "/api/v1/players/{code}/stats/partners"
PERFORMANCE = "/api/v1/players/{code}/stats/performance"
HEAD_TO_HEAD = "/api/v1/players/{code}/stats/head-to-head/{opponent_code}"
ERROR_REF = {"$ref": "#/components/schemas/ErrorResponse"}
RATING_FORMATS = ["singles", "doubles", "mixed_doubles", "doubles_men", "doubles_women"]
NOT_LIVE = "No OPEN rating is live yet"
RELIABILITY_NOTE = "requires any app that shows an OPEN rating to show its reliability"
# ADR 0161: the engine's rule for a player with only self-reported matches.
SELF_REPORTED_CAP = (
    "a player with only self-reported matches stays below 60, however many "
    "they play: 60 or more needs at least 3 matches from a tournament, a "
    "league, or verified rec play in the same rating format."
)
# Stored values from before that rule stay until a replay, and in history.
OLDER_VALUE = "A value stored before this rule started can show more."
# ADR 0167, issue #909: what an app shows players instead of "provisional".
WHAT_TO_SHOW = (
    "Show players the rating with its reliability or reliability_level and, "
    'while no OPEN rating is live, the label "Pilot rating". While established '
    "is false, the level is new or building, which already says so: add no "
    'other label, and do not show players the word "provisional".'
)
WHAT_TO_SHOW_IN_SHORT = (
    'While no OPEN rating is live, label it "Pilot rating". Do not show '
    'players the word "provisional": for a rating that is not established, '
    "the reliability level already says so."
)
PARTNER_LOOKUP = "/api/v1/partner/ratings"
PARTNER_LOOKUP_POST = "/api/v1/partner/ratings/lookup"
PARTNER_PLAYER_RATINGS = "/api/v1/partner/players/{code}/ratings"
PARTNER_PLAYER_HISTORY = "/api/v1/partner/players/{code}/rating-history"


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    found: dict[str, Any] = Client().get("/api/v1/openapi.json").json()
    return found


def _schema(document: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = document["components"]["schemas"][name]
    return found


def _statuses(operation: dict[str, Any]) -> set[str]:
    return {str(code) for code in operation["responses"]}


def _flat(text: str) -> str:
    return " ".join(text.split())


def _texts(value: object) -> Iterator[str]:
    """Every string value in the document, on one line each."""
    if isinstance(value, str):
        yield _flat(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def test_the_lookup_is_documented_with_sign_in(document: dict[str, Any]) -> None:
    operation = document["paths"][LOOKUP]["get"]

    assert operation["operationId"] == "get_player_ratings"
    assert _statuses(operation) == {"200", "401", "403", "404", "422", "429", "503"}
    assert operation.get("security")
    assert operation["security"] == document["paths"][HISTORY]["get"]["security"]
    for status in ("401", "403", "404", "422", "429", "503"):
        content = operation["responses"][status]["content"]["application/json"]
        assert content["schema"] == ERROR_REF, status
    assert "Retry-After" in operation["responses"]["429"]["headers"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PlayerRatingLookupOut"
    }


def test_the_history_is_documented_with_sign_in(document: dict[str, Any]) -> None:
    operation = document["paths"][HISTORY]["get"]

    assert operation["operationId"] == "list_player_rating_history"
    assert _statuses(operation) == {"200", "401", "403", "404", "422", "429", "503"}
    assert operation.get("security")
    for status in ("401", "403", "404", "422", "429", "503"):
        content = operation["responses"][status]["content"]["application/json"]
        assert content["schema"] == ERROR_REF, status


def test_the_history_documents_its_paging_bounds(document: dict[str, Any]) -> None:
    parameters = {
        parameter["name"]: parameter["schema"]
        for parameter in document["paths"][HISTORY]["get"]["parameters"]
    }

    assert parameters["limit"]["minimum"] == 1
    assert parameters["limit"]["maximum"] == 100
    assert parameters["limit"]["default"] == 20
    assert parameters["offset"]["minimum"] == 0
    assert parameters["offset"]["maximum"] == 2**63 - 1
    paged = _schema(document, "PagedRatingHistoryItemOut")
    assert set(paged["required"]) == {"items", "count"}
    assert paged["properties"]["items"]["items"] == {
        "$ref": "#/components/schemas/RatingHistoryItemOut"
    }


@pytest.mark.parametrize(
    "name",
    [
        "RatingOut",
        "LookupRatingOut",
        "RatingHistoryItemOut",
        "PeakRatingOut",
    ],
)
def test_reliability_is_required_and_never_null(
    document: dict[str, Any], name: str
) -> None:
    schema = _schema(document, name)

    assert {"rating", "reliability"} <= set(schema["required"])
    # OPEN takes no external rating (hard rule 5, ADR 0150).
    assert "imported_reliability" not in schema["properties"]
    assert schema["properties"]["reliability"]["type"] == "number"
    assert schema["properties"]["rating"]["type"] == "number"
    assert "anyOf" not in schema["properties"]["reliability"]
    assert RELIABILITY_NOTE in _flat(schema["properties"]["reliability"]["description"])
    assert RELIABILITY_NOTE in _flat(schema["description"])


@pytest.mark.parametrize(
    "name",
    [
        "RatingOut",
        # Extends ``RatingOut``, so it has the same field.
        "LookupRatingOut",
        "PlayerRatingsOut",
        "PartnerPeakRatingOut",
        "PartnerPeakRatingsOut",
        "PartnerRatingsOut",
        "PartnerRatingHistoryItemOut",
    ],
)
def test_demonstration_can_turn_false_without_breaking_the_contract(
    document: dict[str, Any], name: str
) -> None:
    # ADR 0121: OPEN ratings going live must not break the partner contract.
    schema = _schema(document, name)
    demonstration = schema["properties"]["demonstration"]

    assert "demonstration" in schema["required"]
    assert demonstration["type"] == "boolean"
    assert "const" not in demonstration
    assert "enum" not in demonstration
    assert "true today" in demonstration["description"]
    assert "becomes false once OPEN ratings are live" in demonstration["description"]
    assert NOT_LIVE in _flat(schema["description"])


@pytest.mark.parametrize(
    "name",
    [
        "RatingHistoryItemOut",
        "PlayerRatingLookupOut",
        "PeakRatingOut",
        "PlayerPeakRatingsOut",
    ],
)
def test_demonstration_is_required_and_always_true(
    document: dict[str, Any], name: str
) -> None:
    schema = _schema(document, name)

    assert "demonstration" in schema["required"]
    assert schema["properties"]["demonstration"]["const"] is True
    assert NOT_LIVE in _flat(schema["description"])


def test_the_ratings_object_is_keyed_by_rating_format(
    document: dict[str, Any],
) -> None:
    for name, item in (
        ("PlayerRatingsOut", "RatingOut"),
        ("PlayerRatingLookupOut", "LookupRatingOut"),
    ):
        ratings = _schema(document, name)["properties"]["ratings"]

        assert ratings["type"] == "object"
        assert ratings["additionalProperties"] == {
            "$ref": f"#/components/schemas/{item}"
        }
        assert ratings["propertyNames"] == {"$ref": "#/components/schemas/RatingFormat"}
    assert _schema(document, "RatingFormat")["enum"] == RATING_FORMATS


def test_history_kinds_are_documented(document: dict[str, Any]) -> None:
    assert _schema(document, "RatingChangeKind")["enum"] == [
        "live_update",
        "replay",
        "removed",
    ]


@pytest.mark.parametrize("path", [LOOKUP, PEAKS, HISTORY, STATS])
def test_operation_descriptions_name_reliability_and_demonstration(
    document: dict[str, Any], path: str
) -> None:
    description = _flat(document["paths"][path]["get"]["description"])

    assert RELIABILITY_NOTE in description
    assert NOT_LIVE in description


def test_no_rating_schema_holds_an_id_a_delta_or_a_match(
    document: dict[str, Any],
) -> None:
    for name in (
        "RatingOut",
        "LookupRatingOut",
        "PlayerRatingsOut",
        "PlayerRatingLookupOut",
    ):
        fields = set(_schema(document, name)["properties"])
        assert not fields & {"id", "delta", "match", "match_code", "replay"}, name
        assert not fields & {"display_name", "gender_division", "rd"}, name


def test_a_history_item_names_its_match_and_delta_but_no_id(
    document: dict[str, Any],
) -> None:
    schema = _schema(document, "RatingHistoryItemOut")
    fields = set(schema["properties"])

    assert {"match", "delta"} <= set(schema["required"])
    assert schema["properties"]["match"]["anyOf"] == [
        {"type": "string"},
        {"type": "null"},
    ]
    assert schema["properties"]["delta"]["anyOf"] == [
        {"type": "number"},
        {"type": "null"},
    ]
    assert not fields & {"id", "match_code", "replay"}
    assert not fields & {"display_name", "gender_division", "rd"}


def test_the_stats_are_documented_with_sign_in(document: dict[str, Any]) -> None:
    operation = document["paths"][STATS]["get"]

    assert operation["operationId"] == "get_player_stats"
    assert _statuses(operation) == {"200", "401", "403", "404", "422", "429", "503"}
    # The app's session only. The lookup takes an AI assistant's token too.
    session: list[dict[str, list[str]]] = [
        {"SessionTokenAuth": []},
        {"SessionAuth": []},
    ]
    assert operation["security"] == session
    assert document["paths"][LOOKUP]["get"]["security"] == [
        *session,
        {"AssistantApiAuth": []},
    ]
    for status in ("401", "403", "404", "422", "429", "503"):
        content = operation["responses"][status]["content"]["application/json"]
        assert content["schema"] == ERROR_REF, status
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PlayerStatsOut"
    }
    assert NOT_LIVE in _flat(operation["description"])


def test_the_stats_object_is_keyed_by_rating_format(document: dict[str, Any]) -> None:
    stats = _schema(document, "PlayerStatsOut")["properties"]["stats"]

    assert stats["additionalProperties"] == {
        "$ref": "#/components/schemas/FormatStatsOut"
    }
    assert stats["propertyNames"] == {"$ref": "#/components/schemas/RatingFormat"}


@pytest.mark.parametrize("name", ["PlayerStatsOut", "FormatStatsOut"])
def test_stats_are_labeled_demonstration(document: dict[str, Any], name: str) -> None:
    schema = _schema(document, name)

    assert "demonstration" in schema["required"]
    assert schema["properties"]["demonstration"]["const"] is True
    assert NOT_LIVE in _flat(schema["description"])
    assert not set(schema["properties"]) & {"id", "player_id", "display_name"}


@pytest.mark.parametrize(
    ("path", "operation_id", "schema"),
    [
        (PEAKS, "get_player_peak_ratings", "PlayerPeakRatingsOut"),
        (PARTNERS, "list_player_partner_stats", "PlayerPartnerStatsOut"),
        (HEAD_TO_HEAD, "get_player_head_to_head", "HeadToHeadOut"),
        (PERFORMANCE, "get_player_performance", "PlayerPerformanceOut"),
    ],
)
def test_the_records_are_documented_with_sign_in(
    document: dict[str, Any], path: str, operation_id: str, schema: str
) -> None:
    operation = document["paths"][path]["get"]

    assert operation["operationId"] == operation_id
    assert _statuses(operation) == {"200", "401", "403", "404", "422", "429", "503"}
    assert operation["security"] == document["paths"][STATS]["get"]["security"]
    for status in ("401", "403", "404", "422", "429", "503"):
        content = operation["responses"][status]["content"]["application/json"]
        assert content["schema"] == ERROR_REF, status
    assert "Retry-After" in operation["responses"]["429"]["headers"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": f"#/components/schemas/{schema}"
    }


def test_the_head_to_head_takes_two_player_codes(document: dict[str, Any]) -> None:
    parameters = {
        parameter["name"]: parameter
        for parameter in document["paths"][HEAD_TO_HEAD]["get"]["parameters"]
    }

    # view_as is the preview's query option (#440).
    assert set(parameters) == {"code", "opponent_code", "view_as"}
    assert parameters["view_as"]["in"] == "query"
    assert all(
        found["in"] == "path" for name, found in parameters.items() if name != "view_as"
    )


@pytest.mark.parametrize(
    "name", ["RecordOut", "PartnerRecordOut", "PlayerPartnerStatsOut", "HeadToHeadOut"]
)
def test_record_schemas_hold_no_rating_format_or_id(
    document: dict[str, Any], name: str
) -> None:
    fields = set(_schema(document, name)["properties"])

    assert not fields & {"id", "player_id", "rating_format", "rating", "stats"}


def test_a_partner_and_an_opponent_are_participants(document: dict[str, Any]) -> None:
    participant = "#/components/schemas/ParticipantOut"

    partner = _schema(document, "PartnerRecordOut")["properties"]["partner"]
    opponent = _schema(document, "HeadToHeadOut")["properties"]["opponent"]

    assert partner["$ref"] == participant
    assert opponent["$ref"] == participant


def test_results_with_a_partner_say_who_gets_them_and_rate_nobody(
    document: dict[str, Any],
) -> None:
    """Issue #732: only the player's own list has it, and it is about the
    team, never about the partner."""
    record = _schema(document, "PartnerRecordOut")
    field = record["properties"]["versus_expected"]
    schema = _schema(document, "PartnershipVersusExpectedOut")
    operation = _flat(document["paths"][PARTNERS]["get"]["description"])

    assert "versus_expected" not in record["required"]
    assert "Only in your own list" in _flat(field["description"])
    assert "`versus_expected`" in operation
    assert set(schema["properties"]) == {
        "matches_compared",
        "matches_left_out",
        "minimum",
        "needed",
        "average_difference",
        "provisional",
        "demonstration",
    }
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["properties"]["demonstration"]["const"] is True
    for text in (operation, _flat(schema["description"])):
        assert "your team's results in matches you played together" in text
        assert "does not rate" in text
    for name, found in schema["properties"].items():
        assert found.get("description"), name


# A peak is a rating right after one match, and the engine does not report
# ``established`` for one match (#174, ADR 0079). Its reliability says so.
PEAK_SCHEMAS = {"PeakRatingOut", "PartnerPeakRatingOut"}


def _rating_schemas(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every component that serves a rating: one with rating and reliability."""
    return {
        name: schema
        for name, schema in document["components"]["schemas"].items()
        if {"rating", "reliability"} <= set(schema.get("properties", {}))
    }


def test_every_served_rating_carries_established(document: dict[str, Any]) -> None:
    """Issue #418: ``established`` beside every rating, with what it means."""
    schemas = _rating_schemas(document)

    assert {"RatingOut", "RatingHistoryItemOut", "RankingEntryOut"} <= set(schemas)
    for name in PEAK_SCHEMAS:
        properties = schemas.pop(name)["properties"]
        assert not {"established", "reliability_level"} & set(properties), name
    for name, schema in schemas.items():
        established = schema["properties"].get("established")
        assert established is not None, name
        assert "established" in schema["required"], name
        assert established["type"] == "boolean", name
        text = _flat(established["description"])
        assert WHAT_TO_SHOW in text, name
        assert "self-reported matches" in text, name


def test_provisional_is_a_field_for_the_apps_code(document: dict[str, Any]) -> None:
    """Issue #909: what the field means, and that players never read the word."""
    for name, schema in _rating_schemas(document).items():
        if name in PEAK_SCHEMAS:
            continue
        text = _flat(schema["properties"]["provisional"]["description"])
        assert "live updates not yet confirmed by a replay" in text, name
        assert (
            "This is apart from established, and it is a field for your code: do "
            'not show players the word "provisional". While no OPEN rating is '
            'live, the label "Pilot rating" already says that the rating can '
            "change."
        ) in text, name


def test_nothing_tells_an_app_to_show_provisional(document: dict[str, Any]) -> None:
    """Issue #909, ADR 0167: the word is never a label for players."""
    old = re.compile(r"(shown|labeled) as provisional|provisional label", re.IGNORECASE)

    assert [text for text in _texts(document) if old.search(text)] == []


def test_reliability_says_self_reported_matches_count_less(
    document: dict[str, Any],
) -> None:
    """Issue #418: wherever reliability is described, say how matches count."""
    assert {"StoredRatingOut", "ExportRatingHistoryItemOut"} <= set(
        _rating_schemas(document)
    )
    for name, schema in _rating_schemas(document).items():
        text = _flat(schema["properties"]["reliability"]["description"])
        assert "Confirmed self-reported matches count" in text, name
        assert "but less than matches from an organized event" in text, name
        if name in PEAK_SCHEMAS:
            assert "does not say whether the rating was established" in text, name
            # Every replay replaces the rows a peak is read from (#866).
            assert OLDER_VALUE not in text, name
        else:
            assert WHAT_TO_SHOW in text, name
            assert OLDER_VALUE in text, name
        assert SELF_REPORTED_CAP in text.lower(), name


def test_reliability_level_says_what_60_needs(
    document: dict[str, Any],
) -> None:
    """Issue #418, ADR 0161: the level describes reliability to players too."""
    for name, schema in _rating_schemas(document).items():
        if name in PEAK_SCHEMAS:
            continue
        text = _flat(schema["properties"]["reliability_level"]["description"])
        assert SELF_REPORTED_CAP in text.lower(), name
        assert OLDER_VALUE in text, name


@pytest.mark.parametrize(
    ("path", "method"),
    [
        (LOOKUP, "get"),
        (HISTORY, "get"),
        ("/api/v1/players/search", "get"),
        (PARTNER_LOOKUP, "get"),
        (PARTNER_LOOKUP_POST, "post"),
        (PARTNER_PLAYER_RATINGS, "get"),
        (PARTNER_PLAYER_HISTORY, "get"),
    ],
)
def test_rating_operations_say_how_matches_count(
    document: dict[str, Any], path: str, method: str
) -> None:
    description = _flat(document["paths"][path][method]["description"])

    assert WHAT_TO_SHOW_IN_SHORT in description
    assert "Confirmed self-reported matches count, but less than" in description
    assert SELF_REPORTED_CAP in description.lower()
    assert OLDER_VALUE in description


def test_the_ranking_says_how_matches_count(document: dict[str, Any]) -> None:
    """Only established ratings are ranked, so nothing about the others here."""
    description = _flat(document["paths"]["/api/v1/rankings"]["get"]["description"])

    assert "Confirmed self-reported matches count, but less than" in description
    assert SELF_REPORTED_CAP in description.lower()


def test_nothing_says_the_rules_will_tighten_later(document: dict[str, Any]) -> None:
    """ADR 0161 ended the launch choice of ADR 0099, so nothing warns of it."""
    assert "tighten" not in json.dumps(document).lower()


def test_the_performance_takes_singles_or_doubles_and_no_preview(
    document: dict[str, Any],
) -> None:
    parameters = {
        parameter["name"]: parameter
        for parameter in document["paths"][PERFORMANCE]["get"]["parameters"]
    }

    assert set(parameters) == {"code", "format", "start_date", "end_date"}
    assert parameters["format"]["required"] is True
    assert _schema(document, "MatchFormat")["enum"] == ["singles", "doubles"]


def test_the_performance_is_a_demonstration_and_says_values_can_change(
    document: dict[str, Any],
) -> None:
    schema = _schema(document, "PlayerPerformanceOut")
    match = _schema(document, "MatchPerformanceOut")
    description = _flat(document["paths"][PERFORMANCE]["get"]["description"])

    assert schema["properties"]["demonstration"]["const"] is True
    assert set(schema["required"]) == set(schema["properties"])
    assert set(match["required"]) == set(match["properties"])
    assert "rating_format" not in match["properties"]
    assert NOT_LIVE in description
    assert "can change" in description
    for name, found in {**schema["properties"], **match["properties"]}.items():
        assert found.get("description"), name


def test_the_peaks_are_keyed_by_rating_format(document: dict[str, Any]) -> None:
    schema = _schema(document, "PlayerPeakRatingsOut")

    assert schema["properties"]["peaks"]["additionalProperties"] == {
        "$ref": "#/components/schemas/FormatPeaksOut"
    }
    assert schema["properties"]["peaks"]["propertyNames"] == {
        "$ref": "#/components/schemas/RatingFormat"
    }
    assert schema["properties"]["replay"]["anyOf"] == [
        {"$ref": "#/components/schemas/ReplayProvenanceOut"},
        {"type": "null"},
    ]
    assert set(schema["required"]) == set(schema["properties"])


def test_no_peak_schema_names_a_row_a_match_or_a_verdict(
    document: dict[str, Any],
) -> None:
    for name in (
        "ReplayProvenanceOut",
        "PeakRatingOut",
        "FormatPeaksOut",
        "PlayerPeakRatingsOut",
    ):
        fields = set(_schema(document, name)["properties"])
        assert not fields & {"id", "replay_id", "match", "match_code", "delta"}, name
        assert not fields & {"eligible", "division", "gender_division"}, name
        assert "imported_reliability" not in fields, name
        # The engine reports neither for one match (#174).
        assert not fields & {"established", "reliability_level"}, name


def test_a_peak_date_says_who_gets_it(document: dict[str, Any]) -> None:
    field = _schema(document, "PeakRatingOut")["properties"]["reached_on"]
    operation = document["paths"][PEAKS]["get"]

    for text in (_flat(field["description"]), _flat(operation["description"])):
        assert "only on singles, and only when they can see the opponent's" in text


def test_the_window_peak_says_what_it_is_for(document: dict[str, Any]) -> None:
    properties = _schema(document, "FormatPeaksOut")["properties"]
    window_peak = _flat(properties["window_peak"]["description"])

    assert "which division" in window_peak
    assert "Null when" in window_peak
    assert "OPEN does not decide who may enter" in window_peak


@pytest.mark.parametrize("name", ["PlayerPeakRatingsOut", "PartnerPeakRatingsOut"])
def test_the_peaks_state_the_minimum_reliability(
    document: dict[str, Any], name: str
) -> None:
    """Issue #866: the minimum is in the answer, so no app keeps its own."""
    schema = _schema(document, name)
    field = schema["properties"]["minimum_reliability"]

    assert "minimum_reliability" in schema["required"]
    assert field["type"] == "number"
    text = _flat(field["description"])
    assert "lowest reliability a match must leave the player with" in text
    assert "same for every player and rating format" in text
    peaks = _flat(schema["properties"]["peaks"]["description"])
    assert "not enough reliable matches yet" in peaks
    assert "not a low rating" in peaks
    # The other reasons a format can be missing. A partner only ever gets
    # singles and doubles, so no category is hidden from it.
    assert "since the last replay are not in yet" in peaks
    hidden_category = "category may also be one the viewer may not see"
    assert (hidden_category in peaks) == (name == "PlayerPeakRatingsOut")


@pytest.mark.parametrize("name", ["FormatPeaksOut", "PartnerFormatPeaksOut"])
def test_both_peaks_name_the_minimum_reliability(
    document: dict[str, Any], name: str
) -> None:
    for field in _schema(document, name)["properties"].values():
        assert "minimum_reliability or more" in _flat(field["description"])
    window_peak = _schema(document, name)["properties"]["window_peak"]
    text = _flat(window_peak["description"])
    assert "not enough reliable matches in the last window_days days" in text
    assert "since the last replay are not in yet" in text


@pytest.mark.parametrize(
    ("path", "method"),
    [(PEAKS, "get"), (PARTNER_LOOKUP, "get"), (PARTNER_LOOKUP_POST, "post")],
)
def test_the_peak_operations_say_which_matches_count(
    document: dict[str, Any], path: str, method: str
) -> None:
    text = _flat(document["paths"][path][method]["description"])

    assert "reliability was `minimum_reliability` or more" in text
    assert "not enough reliable matches yet" in text
    assert "since the last replay are not in yet" in text


def test_the_lifetime_high_is_from_any_date(document: dict[str, Any]) -> None:
    text = _flat(document["paths"][PEAKS]["get"]["description"])

    assert "`lifetime_high` is the highest from any date" in text
