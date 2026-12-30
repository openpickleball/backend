"""What a person has reviewed on the Operations dashboard (#818, ADR 0165).

``test_dashboard_privacy.py`` compares both lists with the code. A new
metric, a new label, a change of who may see a metric, and a new part for
all staff each fail there until they have an entry here. Read the rules of
ADR 0165 first (OD1 to OD10, OD26, OD32), then write why the entry follows
them. Never add an entry only to make the test pass.
"""

from dataclasses import dataclass
from typing import Final

from apps.operations.registry import ALL_STAFF, SUPERUSERS
from config.request_labels import OPERATION_IDS, PARTNER_CODES, PARTNER_FIELD_CODES

# The names of OPEN's own tasks, from its code. A new task needs its name
# here: read OD2 and OD26, which let all staff see how often each one ran.
_TASKS: Final = (
    "apps.accounts.tasks.sweep_sessions",
    "apps.clubs.tasks.end_organizer_trials",
    "apps.clubs.tasks.review_organizer_verifications",
    "apps.clubs.tasks.run_verification_checks",
    "apps.clubs.tasks.sweep_club_invites",
    "apps.clubs.tasks.sweep_organizer_invites",
    "apps.emails.tasks.send_queued_email",
    "apps.emails.tasks.sweep_queued_emails",
    "apps.exports.tasks.build_data_export",
    "apps.exports.tasks.sweep_data_exports",
    "apps.insights.tasks.release_monthly_charts",
    "apps.insights.tasks.release_weekly_charts",
    "apps.matches.tasks.expire_disputes_and_holds",
    "apps.matches.tasks.expire_unconfirmed_matches",
    "apps.matches.tasks.process_results_file",
    "apps.matches.tasks.run_bulk_void",
    "apps.matches.tasks.send_batch_notices",
    "apps.matches.tasks.send_bulk_void_notices",
    "apps.matches.tasks.send_notice_digests",
    "apps.matches.tasks.send_release_notices",
    "apps.matches.tasks.sweep_bulk_void_runs",
    "apps.matches.tasks.sweep_results_files",
    "apps.network.tasks.refresh_network_snapshot",
    "apps.notifications.tasks.deliver_push",
    "apps.notifications.tasks.send_push",
    "apps.notifications.tasks.sweep_notifications",
    "apps.operations.tasks.roll_up_samples",
    "apps.operations.tasks.take_samples",
    "apps.partners.tasks.clear_expired_tokens",
    "apps.partners.tasks.end_direct_trials",
    "apps.players.tasks.delete_removed_pictures",
    "apps.players.tasks.sweep_profile_pictures",
    "apps.players.tasks.sweep_signup_holds",
    "apps.ratings.tasks.decay_reliability",
    "apps.ratings.tasks.refresh_percentiles",
    "apps.ratings.tasks.replay_ratings",
    "apps.ratings.tasks.send_rating_notices",
    "apps.ratings.tasks.update_ratings_for_match",
    "apps.webhooks.tasks.deliver_event",
    "apps.webhooks.tasks.send_due_events",
    "apps.webhooks.tasks.sweep_events",
    "config.check_scheduled_jobs",
    "config.check_status_page_runs",
    "config.heartbeat",
    "config.ping",
    "other",
)
# How a call to an outside service went, and how long it took (#820).
_SERVICE_RESULTS: Final = (
    *("success", "refused", "rate_limited"),
    *("server_error", "timeout", "no_connection"),
)
_SERVICE_TIMES: Final = (
    *("to_50ms", "to_100ms", "to_200ms", "to_400ms", "to_800ms", "to_1500ms"),
    *("to_3000ms", "to_6000ms", "to_12000ms", "to_25000ms", "over_25000ms"),
)
# The areas of the requests (#808), but the sign-in area (OD32).
_AREAS: Final = ("app", "partner", "public", "admin", "other")

# What OPEN refused, by the name of a limit or by a reason (#816). Each name is
# fixed in the code, and says nothing about who sent the request.
_LIMITS: Final = (
    *("login", "login_failed", "signup", "reset_password", "reset_password_from_key"),
    *("confirm_email", "reauthenticate", "change_password", "manage_email"),
    *("provider_callback", "webauthn_login", "account", "partner", "oauth"),
    *("embed_card", "status_email", "status_webhooks", "status_network"),
    *("status_ratings", "list_listed_organizers", "player_search", "rankings"),
    *("rating-simulation", "data_export", "profile_picture", "picture_report"),
    *("club_members", "club_invite", "club_report", "club_picture"),
    *("club_picture_report", "organizer_invite", "organizer_report"),
    *("organizer_verification_request", "account_verification_request"),
    *("organizer_verification_check", "account_verification_check"),
    *("webhook_url_check", "other"),
)
# Why a partner token was refused, never whose it was.
_TOKEN_REASONS: Final = (
    *("invalid_token", "not_approved", "account_or_client", "insufficient_scope"),
    *("invalid_client", "invalid_grant", "invalid_request", "invalid_scope"),
    *("unauthorized_client", "unsupported_grant_type", "other"),
)
# What was wrong with a URL, never the URL.
_URL_REASONS: Final = (
    *("syntax", "scheme", "credentials", "port", "host", "ip_literal_form"),
    *("address", "dns", "other"),
)


@dataclass(frozen=True, slots=True)
class ReviewedMetric:
    """``why`` says why the name, the labels, and the numbers are safe to
    keep, and why these people may see them."""

    seen_by: str
    why: str
    labels: tuple[str, ...] = ("",)


REVIEWED_METRICS: Final = {
    "queue_length": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How many tasks wait, whatever they are for. The labels are the "
        "queue names in the settings.",
        labels=("default", "ratings", "email", "webhooks"),
    ),
    "emails_waiting": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="One total of all waiting emails, never split by kind (OD32).",
    ),
    "oldest_email_age": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How long the oldest email has waited, not what it is or for whom.",
    ),
    "worker_heartbeat_age": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The age of a time that a scheduled task writes.",
    ),
    "worker_busy": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The share of the time that the worker ran any task.",
    ),
    "tasks_ended": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals of all task runs by how they ended.",
        labels=("succeeded", "failed", "retried", "unfinished"),
    ),
    **{
        name: ReviewedMetric(seen_by=ALL_STAFF, why=why, labels=_TASKS)
        for name, why in {
            "task_starts": "How often each task ran (OD26). It names nobody.",
            "task_successes": "How often each task succeeded (OD26).",
            "task_failures": "How often each task failed, never with its error.",
            "task_retries": "How often each task asked to run again.",
            "task_unfinished": "How often a run of each task never finished.",
            "task_seconds": "The run time of each task, added up.",
        }.items()
    },
    # None for the breached password check, whose calls are mostly sign-ups
    # (OD32).
    **{
        f"{name}_calls": ReviewedMetric(
            seen_by=ALL_STAFF, why=why, labels=_SERVICE_RESULTS
        )
        for name, why in {
            "email": "One total of the calls to Resend by result, never by the "
            "kind of email (OD32).",
            "pictures": "Totals of storage calls by result, never of whose picture.",
            "push": "One total for all push services, never which one: that "
            "describes the player's device.",
            "status_checks": "How often OPEN asked GitHub about its own checks.",
        }.items()
    },
    **{
        f"{name}_call_times": ReviewedMetric(
            seen_by=ALL_STAFF,
            why="How many calls took how long, in fixed ranges (OD30).",
            labels=_SERVICE_TIMES,
        )
        for name in ("email", "pictures", "push", "status_checks")
    },
    "postgres_size": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The size of the whole database, never of one table.",
    ),
    "postgres_connections": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals of all connections to the server by state, never who holds "
        "one or what it runs.",
        labels=("total", "active", "idle", "idle_in_transaction", "other", "limit"),
    ),
    "postgres_oldest_transaction": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How long the oldest one is open, not what it does.",
    ),
    "postgres_round_trip": ReviewedMetric(
        seen_by=ALL_STAFF, why="The time of a query that reads no table."
    ),
    "postgres_transactions": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals of everything that OPEN does in the database: requests, "
        "tasks, and checks together, which says nothing about sign-ins (OD32).",
        labels=("committed", "rolled_back"),
    ),
    "postgres_deadlocks": ReviewedMetric(
        seen_by=ALL_STAFF, why="A total. It names no table or query."
    ),
    "postgres_hit_rate": ReviewedMetric(
        seen_by=ALL_STAFF, why="A share of all blocks read, for the whole database."
    ),
    "valkey_memory": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The memory of the whole server. It names no key.",
        labels=("used", "limit"),
    ),
    "valkey_commands": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="All commands of the cache, the queues, and the counters together.",
    ),
    "valkey_hit_rate": ReviewedMetric(
        seen_by=ALL_STAFF, why="A share of all reads, for the whole server."
    ),
    "valkey_keys_removed": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals of all keys, never the name of one.",
        labels=("evicted", "expired"),
    ),
    "valkey_round_trip": ReviewedMetric(
        seen_by=ALL_STAFF, why="The time of a read of a key that is never set."
    ),
    # Superusers only: how often OPEN refuses is of use to an attacker, and a
    # quiet hour may hold the refusals of one person (OD4, OD26). So there is
    # no finer time than the hour (OD8).
    **{
        f"security_{name}": ReviewedMetric(seen_by=SUPERUSERS, why=why)
        for name, why in {
            "failed_sign_ins": "One total for every address, known or not (OD4).",
            "failed_second_factors": "One total, never by method or Account.",
            "rate_limited": "One total of all limits, never who went over one.",
            "partner_tokens": "One total of all apps, never which one.",
            "outbound": "One total, never the URL, its host, or who gave it.",
            "admin_visits": "One total, never the page or the Account.",
        }.items()
    },
    "security_rate_limited_by_reason": ReviewedMetric(
        seen_by=SUPERUSERS, why="The names of the limits.", labels=_LIMITS
    ),
    "security_partner_tokens_by_reason": ReviewedMetric(
        seen_by=SUPERUSERS,
        why="Fixed reasons, most of them from OAuth, never which app.",
        labels=_TOKEN_REASONS,
    ),
    "security_outbound_by_reason": ReviewedMetric(
        seen_by=SUPERUSERS,
        why="Which rule a URL broke, never the URL.",
        labels=_URL_REASONS,
    ),
    "security_admin_visits_by_reason": ReviewedMetric(
        seen_by=SUPERUSERS,
        why="Which check refused the visit, never whose it was.",
        labels=("not_staff", "no_second_factor", "no_permission", "other"),
    ),
    "requests_by_result": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="One total of all areas but sign-in, so the sign-ins cannot be "
        "worked out from it (OD32).",
        labels=("2xx", "3xx", "4xx", "5xx"),
    ),
    "request_times": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals by area (OD5) and by fixed range (OD30), without sign-in.",
        labels=tuple(f"{area}.{time}" for area in _AREAS for time in _SERVICE_TIMES),
    ),
    "web_busy": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The share of the time that the web handled any request.",
    ),
    "web_at_once": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How many processes were busy in the same second, and how many "
        "there are. It says nothing about who asked.",
        labels=("requests", "processes"),
    ),
    "sign_in_times": ReviewedMetric(
        seen_by="accounts.view_user",
        why="The number of sign-in requests by time, which OD32 keeps from "
        "all staff. They see only the p50 and p95 that come from it.",
        labels=_SERVICE_TIMES,
    ),
    "server_errors": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals by area. OD32 lets all staff see those of the sign-in area.",
        labels=(*_AREAS, "sign_in"),
    ),
    "rate_limited_answers": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals by area, without sign-in (OD32).",
        labels=_AREAS,
    ),
    "web_restarts": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How often OPEN's own processes were replaced or ran over a limit.",
        labels=("restarts", "timeouts"),
    ),
    # OD5 allows the name of any operation here, and only here.
    "operation_errors": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Server errors only, never what works. Sign-in is not in it.",
        labels=(*OPERATION_IDS, "other"),
    ),
    "operation_slow": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Requests over a second only. Sign-in is not in it, not even in "
        "other, because its slow requests are counts behind its p95 (OD32).",
        labels=(*OPERATION_IDS, "other"),
    ),
    "partner_errors": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Totals of all partners by the codes of the public reference, "
        "never by application (OD3). The codes of a refused token are not in it: "
        "how often OPEN refuses one is for superusers (OD26).",
        labels=(*PARTNER_CODES, "other"),
    ),
    "partner_field_errors": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The same for the codes of single fields. It names no field and "
        "holds no value.",
        labels=(*PARTNER_FIELD_CODES, "other"),
    ),
}

# Each fact and section that all staff see, by its tab and its title. One
# behind a permission needs no entry, and a chart follows its metric.
REVIEWED_OPEN_PARTS: Final = {
    ("requests", "Server errors"): "Totals. Of the sign-in area only the errors "
    "are named, which OD32 lets all staff see.",
    ("requests", "How busy the web is"): "A share of the time of all processes.",
    ("requests", "Most requests at once"): "Two numbers of processes.",
    ("requests", "Failing and slow operations"): "Operation ids from the code, "
    "only for errors and slow requests (OD5), and never of the sign-in area.",
    ("requests", "Refused partner requests"): "Codes of the public reference, "
    "with totals of all partners. It names no partner (OD3).",
    ("requests", "Response time of the sign-in area"): "p50 and p95, which OD32 "
    "lets all staff see. They are the ends of fixed ranges, so they do not "
    "change with the number of sign-ins behind them.",
    ("tasks", "Last worker heartbeat"): "A time that a scheduled task writes.",
    ("tasks", "Scheduled tasks"): "Names from the settings, with times and counts.",
    ("tasks", "Workers"): "Queue names. A worker has a number, never its host.",
    ("tasks", "Running now"): "Task names from code, with times.",
    ("tasks", "Task runs"): "Task names from code, with totals and run times.",
    ("tasks", "Failures by task and day"): "Task names from code, with totals.",
    ("tasks", "Queues"): "Queue names from the settings, with totals of tasks.",
    ("data-stores", "Postgres"): "Fixed text.",
    ("data-stores", "Valkey"): "Whether it answers. It names no host.",
    ("data-stores", "Disk"): "The size of the whole database, and its growth.",
    ("data-stores", "Postgres now"): "Totals of connections, locks, and rows of "
    "all tables together (OD32). It names no user, address, or query.",
    ("data-stores", "Largest tables and indexes"): "Names from OPEN's own "
    "models, each with its size alone, which OD32 lets all staff see.",
    ("data-stores", "Valkey now"): "Totals of the whole server. It names no "
    "key, client, or host.",
    ("release", "Migrations not applied"): "A count. It names no migration.",
    ("release", "Last successful status page check"): "The time of a check of "
    "OPEN's own public page.",
    ("release", "Running release"): "A commit of the public code, which the "
    "database checks for its shape (OD12), and times.",
    ("release", "Versions"): "Versions of the software OPEN runs on (OD9). "
    "Valkey's has to look like one, so it can be no host.",
    ("release", "Feature switches"): "On or off, for a fixed list. Never the "
    "value of a setting.",
    ("release", "Optional services"): "Set or not set, for a fixed list. Never "
    "a key or an address.",
    ("delivery", "Emails waiting"): "One total, never split by kind (OD32).",
    ("delivery", "Oldest email"): "A time, not what the email is or for whom.",
    ("delivery", "Emails"): "On time or late, as on the public status page.",
    ("delivery", "Webhook events"): "On time or late, as on the public status page.",
    ("services", "Services now"): "Fixed names and texts, whether each service "
    "works, and the time of its last success. The breached password check shows "
    "only whether it works (OD32), and push names no service.",
    ("ratings", "Latest rating change"): "A time. It names no player.",
    ("ratings", "Oldest unrated match"): "A time. It names no match.",
    ("ratings", "Provisional ratings"): "Totals in singles and in doubles only, "
    "which all staff may see (OD6, OD26).",
    ("ratings", "Replays"): "Times, versions, and config fingerprints (OD9).",
}
