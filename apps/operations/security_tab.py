"""What the Security tab shows (#816, ADR 0165). Superusers only.

- what OPEN refused, by the hour, from the stored samples of
  ``config.security_counts``;
- how many staff Accounts have two-factor, and how many have no passkey;
- how long until a partner secret that is being replaced ends, and until
  Valkey's certificate does.

Every number is a count of events or of days. Nothing here names or leads to a
player, an Account, an application, or an address (OD3, OD4).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from django.contrib.auth import get_user_model
from django.db.models import Count, Min, Q

from apps.charts.components import Status
from apps.operations import registry
from apps.operations.collectors import (
    SECURITY_REASONS,
    SECURITY_TITLES,
    SECURITY_TOTALS,
)
from apps.operations.dashboard import (
    Fact,
    Finding,
    HistoryChart,
    Runbook,
    Unavailable,
    View,
    kept_check,
)
from apps.operations.registry import SUPERUSERS
from apps.operations.release_tab import NOT_KEPT
from apps.operations.thresholds import (
    SECURITY_SPIKE_FACTOR,
    SECURITY_SPIKE_HOURS,
    SECURITY_SPIKE_LEAST,
)
from config import counters
from config.security_counts import OTHER, Kind

_HOUR: Final = timedelta(hours=1)
_DAY: Final = timedelta(days=1)

# What the page calls each reason. A test finds one that is missing.
REASON_NAMES: Final[Mapping[Kind, Mapping[str, str]]] = {
    Kind.RATE_LIMITED: {
        "login": "Sign-in",
        "login_failed": "Sign-in after too many failures",
        "signup": "Sign-up",
        "reset_password": "Asking for a password reset",
        "reset_password_from_key": "Setting a new password after a reset",
        "confirm_email": "Sending the verification email again",
        "reauthenticate": "Confirming the password again",
        "change_password": "Changing the password",
        "manage_email": "Changing the email address",
        "change_sign_in_method": "Changing two-factor methods or provider accounts",
        "provider_callback": "Return from Google or Facebook",
        "webauthn_login": "Sign-in with a passkey",
        "account": "Requests of a signed-in player",
        "partner": "Partner requests",
        "oauth": "Token, revoke, and authorize endpoints",
        "oauth_assistant": "Tokens of one AI assistant",
        "oauth_assistant_player": "Token requests of one player's AI assistant",
        "token_exchange": "Token exchanges for one player",
        "token_exchange_client": "Token exchange without the MCP server's secret",
        "embed_card": "Rating card",
        "status_email": "Public status of emails",
        "status_webhooks": "Public status of webhooks",
        "status_network": "Public network numbers",
        "status_ratings": "Public status of ratings",
        "list_listed_organizers": "Public list of organizers",
        "assistant_reads": "Reads of one player's AI assistants",
        "player_search": "Player search",
        "assistant_search": "Player search of one player's AI assistants",
        "rankings": "Rankings",
        "rating-simulation": "Score simulation",
        "data_export": "Data export",
        "linked_apps": "List of linked apps",
        "linked_app_removal": "Removal of a linked app",
        "profile_picture": "Profile picture upload",
        "picture_report": "Report of a profile picture",
        "club_members": "Club members",
        "club_invite": "Club invitations",
        "club_report": "Report of a Club",
        "club_picture": "Club picture upload",
        "club_picture_report": "Report of a Club picture",
        "organizer_invite": "Organizer invitations",
        "organizer_report": "Report of an Organizer",
        "organizer_verification_request": "Organizer verification request",
        "account_verification_request": "Organizer verification request, each Account",
        "organizer_verification_check": "Organizer domain check",
        "account_verification_check": "Organizer domain check, each Account",
        "webhook_url_check": "Webhook URL check",
        OTHER: "Another limit",
    },
    Kind.PARTNER_TOKENS: {
        "invalid_token": "Access token unknown, expired, or malformed",
        "not_approved": "Access token of an app that is not approved",
        "account_or_client": "Access token of an Account or app that may not use it",
        "insufficient_scope": "Access token without the scope",
        "invalid_client": "Token or revoke request with a wrong client ID or secret",
        "invalid_grant": (
            "Token request with a code or refresh token that is wrong, used, or ended"
        ),
        "invalid_request": "Token or revoke request that is not complete",
        "invalid_scope": "Token request for a scope the app does not have",
        "invalid_target": "Token request with a resource that is not allowed",
        "unauthorized_client": "Token request of an app that may not ask",
        "unsupported_grant_type": "Token request of an unknown kind",
        OTHER: "Another reason",
    },
    Kind.TOKEN_EXCHANGES: {
        "invalid_request": "The request is not valid",
        "invalid_subject_token": "The player's token is unknown or may not be used",
        "unsupported_grant_type": "Another kind of request",
        OTHER: "Another reason",
    },
    Kind.OUTBOUND: {
        "syntax": "The URL is not valid",
        "scheme": "The URL is not https",
        "credentials": "The URL has a user name or password",
        "port": "The port is not allowed",
        "host": "The host name is not valid",
        "ip_literal_form": "An IP address in an unusual form",
        "address": "The address is not public",
        "dns": "The host name was not found",
        OTHER: "Another reason",
    },
    Kind.ADMIN_VISITS: {
        "not_staff": "Not a staff Account",
        "no_second_factor": "Staff without two-factor",
        "no_permission": "Staff without the permission",
        OTHER: "Another reason",
    },
}


# Whether a count is unusual


def judge(view: View) -> Finding:
    """A warning at most: a count says that something is unusual, not that it
    is wrong."""
    from apps.operations import services

    names = {metric.name: kind for kind, metric in SECURITY_TOTALS.items()}
    since = registry.floor(view.now, _HOUR) - SECURITY_SPIKE_HOURS * _HOUR
    found = view.need("recent_refusals", lambda: services.read_samples(names, since))
    # Also when it is not needed, so a page always runs the same queries.
    usual = view.usual_ranges.value
    if not found:
        return Finding(
            Status.QUIET,
            f"Nothing was counted in the last {SECURITY_SPIKE_HOURS} hours.",
        )
    many = {one: count for one, count in found.items() if count >= SECURITY_SPIKE_LEAST}
    # Few refusals are no spike, so only many of them need the usual range.
    if many and usual is None:
        raise Unavailable
    spikes: dict[Kind, tuple[float, float | None]] = {}
    for (name, at), count in many.items():
        ends = (usual or {}).get((name, at.astimezone(UTC).hour))
        high = None if ends is None else ends[1]
        highest, _ = spikes.get(names[name], (0, None))
        if count > max(highest, SECURITY_SPIKE_FACTOR * (high or 0)):
            spikes[names[name]] = (count, high)
    if spikes:
        parts = [_spike_text(kind, *spikes[kind]) for kind in Kind if kind in spikes]
        return Finding(
            Status.WARNING,
            f"Far above the usual range: {', '.join(parts)}.",
            Runbook.SECURITY_SPIKE,
        )
    return Finding(
        Status.OK,
        "No count was far above its usual range in the last "
        f"{SECURITY_SPIKE_HOURS} hours.",
    )


def _spike_text(kind: Kind, count: float, high: float | None) -> str:
    title = SECURITY_TITLES[kind]
    usually = "" if high is None else f", usually up to {high:,.0f}"
    return f"{title[0].lower()}{title[1:]} ({count:,.0f} in one hour{usually})"


# Facts


def _staff(view: View) -> dict[str, int]:
    # Not at the top: it loads the models.
    from apps.accounts.mfa import accounts_with_mfa, accounts_with_passkey

    has_mfa = Q(pk__in=accounts_with_mfa())
    has_passkey = Q(pk__in=accounts_with_passkey())

    def read() -> dict[str, int]:
        accounts = get_user_model().objects.filter(
            Q(is_staff=True) | Q(is_superuser=True), is_active=True
        )
        found: dict[str, int] = accounts.aggregate(
            with_mfa=Count("pk", filter=has_mfa),
            without_mfa=Count("pk", filter=~has_mfa),
            without_passkey=Count("pk", filter=~has_passkey),
        )
        return found

    return view.need("staff_two_factor", read)


def _ends_text(end: datetime, view: View) -> str:
    left = end - view.now
    if left <= timedelta():
        return "ended"
    if left < _DAY:
        return "ends in less than a day"
    return f"ends in {left.days:,} day{'' if left.days == 1 else 's'}"


def _replaced_secret_text(view: View) -> str:
    """The old secret still accepted that ends first, of any application or
    webhook endpoint. One that ended stays on its row, so its time decides."""
    from oauth2_provider.models import get_application_model

    from apps.webhooks.models import WebhookEndpoint

    def read() -> datetime | None:
        ends = [
            model._default_manager.filter(**{f"{field}__gt": view.now}).aggregate(
                first=Min(field)
            )["first"]
            for model, field in (
                (get_application_model(), "previous_client_secret_expires_at"),
                (WebhookEndpoint, "previous_secret_expires_at"),
            )
        ]
        return min((end for end in ends if end is not None), default=None)

    end = view.need("replaced_secrets", read)
    return "none" if end is None else _ends_text(end, view)


def _certificate_text(view: View) -> str:
    """The one certificate OPEN can read from a connection of its own. It asks
    nobody else (OD31)."""
    # With the cache down, asking the same Valkey would only wait again.
    if not view.cache_answers:
        raise Unavailable
    kept = kept_check(
        view, "valkey_certificate", counters.certificate_end, database=False
    )
    if not kept.ok:
        raise Unavailable
    if kept.checked_at is None:
        return NOT_KEPT
    return "no TLS here" if kept.value is None else _ends_text(kept.value, view)


FACTS: Final = (
    Fact("Staff with two-factor", SUPERUSERS, lambda v: f"{_staff(v)['with_mfa']:,}"),
    Fact(
        "Staff without two-factor",
        SUPERUSERS,
        lambda v: f"{_staff(v)['without_mfa']:,}",
    ),
    # They lose the admin once ADMIN_REQUIRE_PASSKEY is on (#979).
    Fact(
        "Staff without a passkey",
        SUPERUSERS,
        lambda v: f"{_staff(v)['without_passkey']:,}",
    ),
    Fact("Oldest partner secret being replaced", SUPERUSERS, _replaced_secret_text),
    Fact("Valkey's certificate", SUPERUSERS, _certificate_text),
)


# Reasons


@dataclass(frozen=True, slots=True)
class ReasonTable:
    title: str
    # The name of a reason and its count, highest first.
    rows: list[tuple[str, str]]


def reasons(view: View) -> dict[str, Any]:
    from apps.operations import services
    from apps.operations.services import TimeRange

    time_range = view.time_range
    totals = view.need(
        f"refusal_reasons_{time_range.slug}",
        lambda: services.read_totals(
            [metric.name for metric in SECURITY_REASONS.values()], time_range
        ),
    )

    def table(kind: Kind, metric: str) -> ReasonTable:
        rows = [
            (REASON_NAMES[kind][label], count)
            for (name, label), count in totals.items()
            if name == metric and count
        ]
        rows.sort(key=lambda row: (-row[1], row[0]))
        return ReasonTable(
            SECURITY_TITLES[kind], [(name, f"{count:,.0f}") for name, count in rows]
        )

    return {
        "tables": [
            table(kind, metric.name) for kind, metric in SECURITY_REASONS.items()
        ],
        "whole_days": time_range is TimeRange.YEAR,
    }


# Charts

CHARTS: Final = tuple(
    HistoryChart(
        kind.replace("_", "-"),
        title,
        SECURITY_TOTALS[kind].name,
        "Count",
        series_label=title,
        usual=True,
    )
    for kind, title in SECURITY_TITLES.items()
)
