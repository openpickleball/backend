"""Every error code a partner can get, in one place (#520).

This module is the one source of truth for the partner error code
reference, ``docs/partners/error-codes.md``, which
``manage.py export_error_codes`` writes from it (``--check`` fails CI when
the committed copy is stale). It lists:

- ``API_ERROR_CODES``: the top-level ``ErrorResponse.code`` of every error
  a partner operation (an operation whose ``auth`` is ``PartnerAuth``)
  can answer, by status. The 409 codes are ``ConflictCode`` members, and
  their meaning is ``CONFLICT_DESCRIPTIONS``' text.
- ``FIELD_ERROR_CODES``: the ``code`` of an item in ``errors``, which a
  partner operation's 422 (and the duplicate match 409) carries.
- ``TOKEN_ERROR_CODES``: the OAuth ``error`` of ``/oauth/token/``, plus the
  ``ErrorResponse`` codes of its body limit, its throttle, and an outage.

The tests check codes found in the code against the entries, and the
409 entries both ways against the partner operations' documented codes.
Each entry gives the status, what the code means, whether the same
request can succeed if sent again (``Retry``), and what the platform
should do. Codes that first-party code sets but no partner operation
answers are listed in ``NOT_PARTNER_CODES`` and
``NOT_PARTNER_FIELD_CODES`` with the reason, so the tests in
``config/tests/test_error_codes.py`` can tell a new code without an entry
from one that never reaches a partner. Never put a submitted value, a
player, or a real record in an entry: the page is public.
"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from django.conf import settings

from apps.matches.services import DuplicateKind
from config.conflicts import CONFLICT_DESCRIPTIONS, ConflictCode


class Retry(StrEnum):
    """Whether sending the same request again can succeed."""

    NO = "no"
    AFTER_FIX = "after_fix"
    AFTER_CHANGE = "after_change"
    AFTER_WAIT = "after_wait"
    NEW_TOKEN = "new_token"  # noqa: S105 - a retry rule's name


RETRY_TEXT: Final[dict[Retry, str]] = {
    Retry.NO: "No.",
    Retry.AFTER_FIX: "Only after you fix the request.",
    Retry.AFTER_CHANGE: "Only after something changes in OPEN.",
    Retry.AFTER_WAIT: "Yes, after the `Retry-After` wait.",
    Retry.NEW_TOKEN: "Yes, with a new access token.",
}


@dataclass(frozen=True)
class ErrorCode:
    """One code: its status, meaning, retry rule, and the platform's action."""

    code: str
    status: int
    meaning: str
    retry: Retry
    action: str


def _conflict(code: ConflictCode, retry: Retry, action: str) -> ErrorCode:
    """A 409 entry whose meaning is the code's own description."""
    description = CONFLICT_DESCRIPTIONS[code]
    return ErrorCode(
        code.value, 409, description[0].upper() + description[1:], retry, action
    )


API_ERROR_CODES: Final[tuple[ErrorCode, ...]] = (
    ErrorCode(
        "bad_request",
        400,
        "The JSON body or the query string could not be read, such as "
        "malformed JSON or a malformed percent encoding.",
        Retry.AFTER_FIX,
        "Send valid JSON and a correctly encoded query string.",
    ),
    ErrorCode(
        "unauthorized",
        401,
        "The request has no access token, or the token is not valid: unknown, "
        "expired, revoked, or its application is not approved now. The "
        '`WWW-Authenticate` header carries `error="invalid_token"` when a '
        "token was sent. It never says why.",
        Retry.NEW_TOKEN,
        "Get a new access token from `/oauth/token/` and send the request "
        "again once. If that token also gets 401, check that your "
        "application is still approved.",
    ),
    ErrorCode(
        "forbidden",
        403,
        "Your application may not do this, for example submit a match for "
        "this Event, or a match with no Event without approval to submit "
        "matches directly or with a Club that has not granted your "
        "application. It also answers a match with no Event that names a "
        "Club that is not available now, because an OPEN moderator took its "
        "page down, and a match for an Event whose own Club is not "
        "available. The answer never says which rule refused it. "
        "Creating rating cards answers it for a player's token.",
        Retry.AFTER_CHANGE,
        "Check that the Event's Organizer owns or granted your application "
        "and is verified, and that the match's Club allows that Organizer. "
        "For a match with no Event, check that your application is approved "
        "to submit matches directly, and that the Club it names grants your "
        "application, or leave out `club`. A Club that is not available now "
        "works again, with its grants, once its page is back. Do not retry "
        "until that changes. "
        "To create rating cards, use a client credentials token.",
    ),
    ErrorCode(
        "insufficient_scope",
        403,
        "The access token is valid but does not hold a scope this operation "
        "needs. The `WWW-Authenticate` header names the operation's scopes.",
        Retry.NEW_TOKEN,
        "Ask for a token with the scope. If your application's Scope Set "
        "does not hold it, ask OPEN for production access with a wider set. "
        "For a player's token, send the player through Log in with OPEN again "
        "with the scope: a refresh never adds one.",
    ),
    ErrorCode(
        "player_token_required",
        403,
        "The operation needs a player's token from Log in with OPEN, and this "
        "token has none (a client credentials token), or the player is not "
        "shared with partners. It never says which.",
        Retry.NO,
        "Use the access token from the player's Log in with OPEN sign-in.",
    ),
    ErrorCode(
        "not_found",
        404,
        "No record your application may see has this code. An unknown code, "
        "a malformed one, and a record your application may not see all get "
        "this same answer.",
        Retry.NO,
        "Check the code. Do not retry.",
    ),
    _conflict(
        ConflictCode.CONFLICT,
        Retry.NO,
        "Read the match to see its current status before you change it. If your "
        "application is in its trial period, or the match waits for its players, "
        "leave it to them: they confirm, dispute, or vouch for it.",
    ),
    _conflict(
        ConflictCode.DUPLICATE_MATCH,
        Retry.NO,
        "The match is already recorded, by you or by another sender: do not "
        "send it again. One exception: the players confirmed their own report of "
        "it first, and your other match of that day is held. Once that other "
        "match is recorded, send this one once more with its own "
        "`external_id`. It is refused again, and that ends the hold. When the error "
        "item has `existing_code`, that is the earlier match's OPEN Code. A "
        "repeated `external_id` after a timeout means your first request "
        "was recorded, but that match may be voided now: see "
        "`duplicate_external_id` below.",
    ),
    _conflict(
        ConflictCode.PLATFORM_LINK_TAKEN,
        Retry.NO,
        "Check which player this platform player ID belongs to on your "
        "platform. Do not retry.",
    ),
    _conflict(
        ConflictCode.WEBHOOK_ENDPOINT_LIMIT,
        Retry.AFTER_CHANGE,
        "Delete an endpoint you no longer use, or change one instead of "
        "creating another. One that is turned off counts too.",
    ),
    _conflict(
        ConflictCode.WEBHOOK_ENDPOINT_OFF,
        Retry.AFTER_CHANGE,
        "Turn the endpoint on with `active` true, then ask for the test event again.",
    ),
    _conflict(
        ConflictCode.WEBHOOK_EVENT_NOT_CHOSEN,
        Retry.AFTER_CHANGE,
        "Add the type to the endpoint's `events`, or ask for one it already has.",
    ),
    ErrorCode(
        "too_large",
        413,
        "The request body is over the size limit (2.5 MiB). OPEN answers "
        "before it reads the body.",
        Retry.AFTER_FIX,
        "Send a smaller body, for example fewer matches in a bulk request.",
    ),
    ErrorCode(
        "validation_error",
        422,
        "Some input is not valid. `errors` has one item per problem, each "
        "with `field` (the path, such as `body.games.1`), a `code` from the "
        "field codes below, and a message.",
        Retry.AFTER_FIX,
        "Fix each item in `errors`, then send the request again.",
    ),
    ErrorCode(
        "throttled",
        429,
        "Your application sent more requests than its limit for a minute or "
        "a day. Every token of the application shares one budget. Webhook "
        "URL checks have a lower limit of their own.",
        Retry.AFTER_WAIT,
        "Wait the number of seconds in the `Retry-After` header, then send "
        "the request again. Slow down or batch your requests.",
    ),
    ErrorCode(
        "unavailable",
        503,
        "OPEN cannot answer right now. It is a problem at OPEN, not in your request.",
        Retry.AFTER_WAIT,
        "Wait the number of seconds in the `Retry-After` header, then send "
        "the request again. Wait longer each time it fails. Send a match "
        "again with the same `external_id`: if OPEN did record it the first "
        "time, you get `duplicate_match`, never a second match.",
    ),
)

# The 422 field codes, and the two duplicate match item codes of a 409.
FIELD_ERROR_CODES: Final[tuple[ErrorCode, ...]] = (
    ErrorCode(
        DuplicateKind.DUPLICATE_MATCH.value,
        409,
        "On field `match`: the same teams, date, and scores were already "
        "recorded by another sender, or by you under another `external_id` "
        "while that match is disputed. It is also the answer when a dispute "
        "took these scores away from a match that day and one with them is "
        "recorded again.",
        Retry.NO,
        "Do not send the match again, except in the one case that "
        "`duplicate_match` describes above. Use `existing_code` when the item "
        "has it.",
    ),
    ErrorCode(
        DuplicateKind.DUPLICATE_EXTERNAL_ID.value,
        409,
        "On field `external_id`: your application already used this `external_id`.",
        Retry.NO,
        "Do not assume that the earlier match counts: it may be voided, and a "
        "voided match keeps its `external_id`. Read the match that "
        "`existing_code` names and check its `status`. If it is not voided, do "
        "not send it again: a retry with a new `external_id` counts the match "
        "twice. If you voided it by mistake or to move it to another Event, and "
        "no player was disputing it then, a person can decide to send it again "
        "once with a new `external_id`. Use that ID for every retry. Otherwise "
        "do not send it again. A different match always needs its own "
        "`external_id`.",
    ),
    ErrorCode(
        "missing",
        422,
        "A required value is missing.",
        Retry.AFTER_FIX,
        "Send the value.",
    ),
    ErrorCode(
        "invalid",
        422,
        "The value is not valid: the wrong type or shape, a webhook event "
        "named twice, a character not allowed (such as a control character), "
        "or an Organizer that does not act for your application.",
        Retry.AFTER_FIX,
        "Fix the value the item's `field` names.",
    ),
    ErrorCode(
        "blank",
        422,
        "The value is empty or only spaces.",
        Retry.AFTER_FIX,
        "Send a value, or leave the field out where it is optional.",
    ),
    ErrorCode(
        "whitespace",
        422,
        "The value starts or ends with a space.",
        Retry.AFTER_FIX,
        "Trim the value.",
    ),
    ErrorCode(
        "too_long",
        422,
        "The value or list is over its limit.",
        Retry.AFTER_FIX,
        "Shorten the value, or split the list over several requests.",
    ),
    ErrorCode(
        "too_short",
        422,
        "The list has no values.",
        Retry.AFTER_FIX,
        "Send at least one value.",
    ),
    ErrorCode(
        "match_count",
        422,
        "A bulk request has no matches or more than 100.",
        Retry.AFTER_FIX,
        "Send from 1 to 100 matches per request.",
    ),
    ErrorCode(
        "invalid_choice",
        422,
        "The value is not one of the allowed choices, such as a `format`, "
        "`scoring_type`, `game_target`, `win_by`, `best_of`, or `match_type` "
        "(`self_reported` is not a choice there), a webhook endpoint's "
        "`events`, a webhook test event's `type`, or a `status` filter.",
        Retry.AFTER_FIX,
        "Send one of the values the API reference lists.",
    ),
    ErrorCode(
        "player_reference",
        422,
        "A player reference must have exactly one of `code` and `platform_player_id`.",
        Retry.AFTER_FIX,
        "Send either the player's OPEN Code or your platform player ID.",
    ),
    ErrorCode(
        "unknown_player",
        422,
        "No player has this OPEN Code, or the player's account is not active.",
        Retry.AFTER_FIX,
        "Check the code. Do not retry with the same code.",
    ),
    ErrorCode(
        "unmapped_player",
        422,
        "No confirmed link maps this platform player ID to a player for the "
        "Event's Organizer, or the linked player's account is not active. "
        "On a match with no Event, only the player's own Log in with OPEN "
        "link counts, never an Organizer's. Not checked while the Event is "
        "unknown.",
        Retry.AFTER_CHANGE,
        "If the player has no link, ask the Organizer to link and confirm "
        "the player, or have the player link through Log in with OPEN, then "
        "send the match again. For a match with no Event, the player must "
        "link through Log in with OPEN, or send the player's OPEN Code. A "
        "player whose account is not active cannot be named.",
    ),
    ErrorCode(
        "unknown_event",
        422,
        "No Event has this OPEN Code. Nothing else in the match is checked.",
        Retry.AFTER_FIX,
        "Check the Event code with the Organizer.",
    ),
    ErrorCode(
        "unknown_club",
        422,
        "No Club has this OPEN Code, or the Club is not available now, "
        "because an OPEN moderator took its page down.",
        Retry.AFTER_FIX,
        "Check the Club code, or leave `club` out.",
    ),
    ErrorCode(
        "team_size",
        422,
        "A team has the wrong number of players for the match's format.",
        Retry.AFTER_FIX,
        "Send one player per team for singles and two for doubles.",
    ),
    ErrorCode(
        "duplicate_player",
        422,
        "A team lists the same player more than once.",
        Retry.AFTER_FIX,
        "List each player once.",
    ),
    ErrorCode(
        "player_on_both_teams",
        422,
        "The same player is on both teams.",
        Retry.AFTER_FIX,
        "Fix the teams.",
    ),
    ErrorCode(
        "no_games",
        422,
        "The match has no games.",
        Retry.AFTER_FIX,
        "Send at least one game.",
    ),
    ErrorCode(
        "too_many_games",
        422,
        "The match has more games than the most allowed.",
        Retry.AFTER_FIX,
        "Send only the games played.",
    ),
    ErrorCode(
        "invalid_score",
        422,
        "A game's scores are not two whole numbers.",
        Retry.AFTER_FIX,
        "Send each game as two whole numbers.",
    ),
    ErrorCode(
        "negative_score",
        422,
        "A game has a negative score.",
        Retry.AFTER_FIX,
        "Fix the score.",
    ),
    ErrorCode(
        "tie",
        422,
        "A game ends in a tie.",
        Retry.AFTER_FIX,
        "Fix the score.",
    ),
    ErrorCode(
        "target_not_reached",
        422,
        "A game's winner did not reach the game target.",
        Retry.AFTER_FIX,
        "Fix the score or the `game_target`.",
    ),
    ErrorCode(
        "not_won_by_two",
        422,
        "A game that ended at the target was not won by two points, with a "
        "`win_by` of 2.",
        Retry.AFTER_FIX,
        "Fix the score or the `win_by`.",
    ),
    ErrorCode(
        "played_past_target",
        422,
        "A game played past the target did not end when one team led by the "
        "`win_by` margin.",
        Retry.AFTER_FIX,
        "Fix the score, the `game_target`, or the `win_by`.",
    ),
    ErrorCode(
        "above_score_cap",
        422,
        "A game's score is above the `score_cap`.",
        Retry.AFTER_FIX,
        "Fix the score or the `score_cap`.",
    ),
    ErrorCode(
        "capped_score_unreachable",
        422,
        "A game that reached the `score_cap` has a losing score more than "
        "the `win_by` margin behind, which play could not reach.",
        Retry.AFTER_FIX,
        "Fix the score, the `score_cap`, or the `win_by`.",
    ),
    ErrorCode(
        "not_decided",
        422,
        "The games do not decide the match.",
        Retry.AFTER_FIX,
        "Send every game played, or fix `best_of`.",
    ),
    ErrorCode(
        "game_after_decided",
        422,
        "A game comes after the match was already decided.",
        Retry.AFTER_FIX,
        "Send only the games played, or fix `best_of`.",
    ),
    ErrorCode(
        "cannot_infer",
        422,
        "The games do not decide a best of 1, 3, or 5 match, so OPEN cannot "
        "work out `best_of`.",
        Retry.AFTER_FIX,
        "Send `best_of`.",
    ),
    ErrorCode(
        "future_date",
        422,
        "The date played is in the future.",
        Retry.AFTER_FIX,
        "Send the date the match was played.",
    ),
    ErrorCode(
        "too_old",
        422,
        "The match was played more than 30 days before OPEN received it, "
        "counted in UTC days. For a correction that changes the date, the "
        "days count from when the first match in its chain of corrections "
        "was recorded.",
        Retry.AFTER_FIX,
        "Check the date. If you sent this match before, list your matches by "
        "`external_id` first: the earlier request may have recorded it. The "
        "list leaves out a match the players reported themselves that your "
        "submission confirmed. If the match was never sent and the date is "
        "right, OPEN cannot take it. A correction may always keep the stored "
        "date.",
    ),
    ErrorCode(
        "invalid_played_at",
        422,
        "The start time in `played_at` is not in the form "
        "`YYYY-MM-DDTHH:MM` and a UTC offset, it does not exist, or its "
        "offset is not from `-12:00` to `+14:00`. Seconds are optional.",
        Retry.AFTER_FIX,
        "Send a time such as `2026-06-01T18:30-05:00`, or leave `played_at` out.",
    ),
    ErrorCode(
        "utc_offset_required",
        422,
        "The start time in `played_at` has no UTC offset, or has `Z` or "
        "`-00:00`, which do not say the offset of the place.",
        Retry.AFTER_FIX,
        "Send the local time and UTC offset where the match was played. Do "
        "not change `Z` to `+00:00`: OPEN reads that as the offset of the "
        "place.",
    ),
    ErrorCode(
        "played_at_not_on_played_on",
        422,
        "The date written in `played_at` is not `played_on`.",
        Retry.AFTER_FIX,
        "Send the local time where the match was played, on the date played.",
    ),
    ErrorCode(
        "outside_event_dates",
        422,
        "The date played is outside the Event's dates.",
        Retry.AFTER_FIX,
        "Check the date, or the Event.",
    ),
    ErrorCode(
        "match_type_required",
        422,
        "A match with no Event needs a `match_type`.",
        Retry.AFTER_FIX,
        "Send `event` if the match belongs to an Event. If it has no Event, send "
        "`match_type`: `tournament`, `league`, or `rec_verified`.",
    ),
    ErrorCode(
        "match_type_with_event",
        422,
        "A match with an Event takes its match type from the Event.",
        Retry.AFTER_FIX,
        "Leave out `match_type` when you send an `event`.",
    ),
    ErrorCode(
        "reason_required",
        422,
        "A disputed match is corrected or voided only with a `reason`.",
        Retry.AFTER_FIX,
        "Send a `reason` in the JSON body. Never name a player in it.",
    ),
    ErrorCode(
        "reason_refused",
        422,
        "A `reason` was sent for a match that is not disputed.",
        Retry.AFTER_FIX,
        "Leave `reason` out.",
    ),
    ErrorCode(
        "webhook_url",
        422,
        "The webhook URL may not be used. It must be https on port 443, at "
        "most 2048 characters, with no user name, password, `#fragment`, "
        "space, or backslash, and with everything in the path and query but "
        "plain ASCII percent-encoded. Use a host name that resolves to "
        "public addresses only. An IP address is accepted if it is public. "
        "Only the partner sandbox also takes `http://host.docker.internal:<port>`, "
        "with a port from 1024 to 65535. "
        "The answer never says which rule refused it.",
        Retry.AFTER_FIX,
        "Check each of these rules. If the name is new, check that public "
        "DNS answers it, then send the request again.",
    ),
)

# The OAuth errors of /oauth/token/ (RFC 6749, section 5.2, and RFC 8707,
# section 2), and the ErrorResponse codes of the body limit, the throttle, and
# an outage on that path.
TOKEN_ERROR_CODES: Final[tuple[ErrorCode, ...]] = (
    ErrorCode(
        "invalid_request",
        400,
        "A parameter is missing, repeated, or not valid, such as a missing "
        "PKCE `code_verifier` or a changed `redirect_uri`, or an AI "
        "assistant's authorize request with no `state`.",
        Retry.AFTER_FIX,
        "Fix the request's parameters.",
    ),
    ErrorCode(
        "invalid_client",
        401,
        "The client could not be authenticated: an unknown `client_id`, a "
        "wrong or rotated-out client secret, or an application that lost "
        "its approval while the request ran. Every request must "
        "authenticate with the client secret, except an AI assistant's: it "
        "sends only its `client_id`, and gets this error when it sends a "
        "secret, or when it may not connect players now.",
        Retry.AFTER_FIX,
        "Check the `client_id` and secret. After a secret rotation, use the "
        "new secret. For an AI assistant, send no secret, and check that OPEN "
        "has approved it to connect players.",
    ),
    ErrorCode(
        "invalid_grant",
        400,
        "The authorization code or refresh token is not valid: expired, "
        "revoked, issued to another application, used, or used by another "
        "request at the same moment, or its player's account is no longer "
        "active. The password grant always gets it.",
        Retry.NO,
        "If another request of yours refreshed the same token at the same "
        "moment, use the refresh token it stored. If that one is refused "
        "too, or no other request refreshed it, start Log in with OPEN "
        "again to get a new code.",
    ),
    ErrorCode(
        "unauthorized_client",
        400,
        "Your application may not get a token now: it is not approved, or "
        "it is suspended or revoked, it lacks the Log in with OPEN approval "
        "for this grant, or OPEN does not issue the grant (such as the "
        "device code grant). An AI assistant gets `invalid_client` instead.",
        Retry.AFTER_CHANGE,
        "Wait for OPEN to approve the application. Do not retry in a loop.",
    ),
    ErrorCode(
        "unsupported_grant_type",
        400,
        "The token endpoint does not know this grant type, such as "
        "`implicit`. OPEN issues `client_credentials`, "
        "`authorization_code`, and `refresh_token`.",
        Retry.AFTER_FIX,
        "Use one of the grant types OPEN issues.",
    ),
    ErrorCode(
        "invalid_scope",
        400,
        "No scope was named, a scope was named twice, or a scope is outside "
        "your application's Scope Set (or outside the linking scopes for a "
        "player's grant). An AI assistant has no Scope Set: only "
        "`players:read` is valid. A refresh whose scopes the application no longer "
        "holds gets it too.",
        Retry.AFTER_FIX,
        "Name each scope you need once, from your Scope Set. An AI assistant "
        "names `players:read`.",
    ),
    ErrorCode(
        "invalid_target",
        400,
        "The `resource` parameter is not an absolute URI, or names a resource "
        "that the authorization code or refresh token was not issued for. For "
        "an AI assistant: the request does not name OPEN's MCP server as its "
        "one `resource`.",
        Retry.AFTER_FIX,
        "Leave `resource` out. OPEN does not need it. An AI assistant must "
        "send `resource=https://mcp.openpb.org/mcp`, exactly so, in every "
        "authorize, code exchange, and refresh request.",
    ),
    ErrorCode(
        "too_large",
        413,
        "The request body is over the size limit. This body is an "
        "`ErrorResponse`, not an OAuth error.",
        Retry.AFTER_FIX,
        "Send a smaller body.",
    ),
    ErrorCode(
        "throttled",
        429,
        "Too many requests from your IP address to `/oauth/` for a minute or "
        "a day. For an AI assistant also: too many for one player, or for all "
        "its players together. This body is an `ErrorResponse`, not an OAuth "
        "error.",
        Retry.AFTER_WAIT,
        "Wait the number of seconds in `Retry-After`. A code or refresh token "
        "you sent still works then, if it has not expired. Reuse an access token "
        "until it expires instead of asking for one per request.",
    ),
    ErrorCode(
        "unavailable",
        503,
        "OPEN cannot answer right now. It is a problem at OPEN, not in your "
        "request. This body is an `ErrorResponse`, not an OAuth error.",
        Retry.AFTER_WAIT,
        "Wait the number of seconds in `Retry-After`, then send the request "
        "again. An access token you already have stays valid until "
        "it expires.",
    ),
)

# Codes first-party code sets in an ErrorResponse that no partner
# operation or /oauth/token/ answers, with the reason.
NOT_PARTNER_CODES: Final[dict[str, str]] = {
    "mfa_required": "signed-in Account operations only",
    "agreements_required": "signed-in Account operations only",
    "reauthentication_required": "signed-in Account operations only",
    "link_not_allowed": "the player's Log in with OPEN consent page only",
    "organizer_trial": "an Organizer member's own match operations only",
    "change_window_closed": (
        "an Organizer member's own match operations, results uploads, and "
        "their previews only"
    ),
    "method_not_allowed": "ninja answers a wrong method with plain text",
    "error": "only a status with no code of its own, such as a view's own 503",
}

# Field codes set in a module that FIELD_CODE_MODULES scans which no
# partner operation answers, with the reason.
NOT_PARTNER_FIELD_CODES: Final[dict[str, str]] = {
    "region_required": "player rankings only",
    "too_deep": "player rankings only",
    "too_large": "player rankings only",
    "invalid_characters": "player rankings only",
    "string_type": "player rankings only (pydantic's own type errors aside)",
    "mixed_player_references": "partner references become Players before the check",
    "invalid_player": "partner references become Players before the check",
    "match_type_refused": (
        "a partner's refused label fails the schema first, as "
        "`invalid_choice`; the other case is an Account submitter"
    ),
}

# The modules whose literal field codes can reach a partner operation:
# every module that holds a partner operation's view, and the schemas
# and services they read input with.
FIELD_CODE_MODULES: Final[tuple[str, ...]] = (
    "apps/embed/api.py",
    "apps/embed/schemas.py",
    "apps/matches/api.py",
    "apps/matches/partner_reads.py",
    "apps/matches/partner_submissions.py",
    "apps/matches/schemas.py",
    "apps/matches/services.py",
    "apps/matches/start_time.py",
    "apps/matches/submission_format.py",
    "apps/partners/api.py",
    "apps/platform_links/player_api.py",
    "apps/platform_links/schemas.py",
    "apps/ratings/api.py",
    "apps/ratings/schemas.py",
    "apps/webhooks/api.py",
    "apps/webhooks/schemas.py",
)

REGENERATE: Final = "uv run python manage.py export_error_codes"

_STATUS_NAMES: Final[dict[int, str]] = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    413: "Content Too Large",
    422: "Unprocessable Content",
    429: "Too Many Requests",
    503: "Service Unavailable",
}

_HEADER: Final = f"""<!--
Generated by `{REGENERATE}` from `config/error_codes.py`.
Do not edit this file by hand. CI fails when it is out of date.
-->

# Error codes

Every error code a partner operation of the OPEN API and the token
endpoint `/oauth/token/` can return, with what it means, whether sending
the same request again can succeed, and what your platform should do.

## Rules you can rely on

- **Codes are stable within `/api/v1/`.** A code keeps its name and its
  meaning for as long as `/api/v1/` exists. A new code may be added; branch
  on the codes you handle and treat any other code by its HTTP status.
- **Messages are not stable.** A `message` is for people. Its text can
  change at any time. Never parse it, and never branch on it.
- **A message never repeats a value you sent.** Validation messages are
  fixed text, so they are safe to log and show.
- **Every API error has one body**, an `ErrorResponse`:

  ```json
  {{
    "code": "validation_error",
    "message": "The request is not valid.",
    "errors": [
      {{"field": "body.games.1", "code": "tie", "message": "Game 2 cannot end in a tie."}}
    ]
  }}
  ```

  `code` is the code in the tables below. `errors` is empty except for a
  422, which has one item per problem, and a duplicate match 409, which
  has one item. A duplicate match item may also carry `existing_code`, the
  earlier match's OPEN Code, when your application may know that match.
- **A bulk submission or check reports each refused match in its 200
  answer**, under `failed`, with the same `code`, `message`, and `errors`
  the single submission would send (`forbidden`, `duplicate_match`, or
  `validation_error`). There the status in the tables does not apply.
- **The token endpoint answers in OAuth's format**: a JSON body whose
  `error` holds the code, as RFC 6749 describes. Its 413, 429, and
  503 are `ErrorResponse` bodies.
- A path that matches no operation gets a plain 404 page, a wrong method a
  plain-text 405, and a request line over 8190 bytes a 414 before OPEN reads
  it. None of these has an error body.
"""


def error_codes_path() -> Path:
    """The committed reference, ``docs/partners/error-codes.md``."""
    return Path(settings.BASE_DIR) / "docs" / "partners" / "error-codes.md"


def _cell(text: str) -> str:
    """Table cell text. No entry may hold a pipe or a line break."""
    if "|" in text or "\n" in text:
        raise ValueError("An error code entry may not hold a pipe or line break.")
    return text


def _table(entries: tuple[ErrorCode, ...], with_status: bool) -> list[str]:
    head = ["Code", "Meaning", "Retry?", "What to do"]
    if with_status:
        head.insert(1, "Status")
    lines = [
        "| " + " | ".join(head) + " |",
        "| " + " | ".join("---" for _ in head) + " |",
    ]
    for entry in entries:
        cells = [
            f"`{entry.code}`",
            entry.meaning,
            RETRY_TEXT[entry.retry],
            entry.action,
        ]
        if with_status:
            cells.insert(1, str(entry.status))
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return lines


def render_error_codes() -> str:
    """The reference as Markdown text, the same on every run."""
    lines = [_HEADER, "## API errors", ""]
    lines.append(
        "The top-level `code` of an error from a partner operation, by status."
    )
    for status in sorted({entry.status for entry in API_ERROR_CODES}):
        entries = tuple(e for e in API_ERROR_CODES if e.status == status)
        lines += ["", f"### {status} {_STATUS_NAMES[status]}", ""]
        lines += _table(entries, with_status=False)
    lines += [
        "",
        "## Field codes",
        "",
        "The `code` of an item in `errors`. A 422 `validation_error` carries "
        "one item per problem, and a 409 `duplicate_match` one item. The "
        "item's `field` is the path of the value, such as `body.team_a.0` or, "
        "in a bulk request, `body.matches.3.games.1`. Codes not listed here "
        "come from the schema validator (such as `string_type` or "
        "`int_parsing`) or from a database rule; treat each as a value to "
        "fix.",
        "",
    ]
    lines += _table(FIELD_ERROR_CODES, with_status=True)
    lines += [
        "",
        "## Token endpoint errors",
        "",
        "The `error` of an answer from `/oauth/token/`, and the `code` of its "
        "413, 429, and 503.",
        "",
    ]
    lines += _table(TOKEN_ERROR_CODES, with_status=True)
    return "\n".join(lines) + "\n"
