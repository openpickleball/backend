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
    "apps.accounts.tasks.send_waiting_device_notices",
    "apps.accounts.tasks.sweep_sessions",
    "apps.clubs.tasks.end_organizer_trials",
    "apps.clubs.tasks.open_unusual_reviews",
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
    "apps.partners.tasks.check_token_exchange_failures",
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
# How long a match waited for its live rating update (#812).
_WAITS: Final = (
    *("to_5000ms", "to_15000ms", "to_30000ms", "to_60000ms", "to_120000ms"),
    *("to_300000ms", "to_600000ms", "to_1800000ms", "to_3600000ms"),
    *("to_21600000ms", "over_21600000ms"),
)
# How long the players of a match took to confirm it (#813).
_CONFIRM_TIMES: Final = (
    *("to_3600000ms", "to_14400000ms", "to_43200000ms", "to_86400000ms"),
    *("to_172800000ms", "to_259200000ms", "to_432000000ms", "to_604800000ms"),
    *("to_1209600000ms", "to_2592000000ms", "over_2592000000ms"),
)
# How a match came in, never from whom, and singles or doubles (OD6).
_MATCH_KINDS: Final = tuple(
    f"{source}.{name}"
    for source in ("player", "organizer", "results_file", "partner_app")
    for name in ("singles", "doubles")
)
# The areas of the requests (#808), but the sign-in area (OD32).
_AREAS: Final = ("app", "partner", "public", "admin", "other")

# What OPEN refused, by the name of a limit or by a reason (#816). Each name is
# fixed in the code, and says nothing about who sent the request.
_LIMITS: Final = (
    *("login", "login_failed", "signup", "reset_password", "reset_password_from_key"),
    *("confirm_email", "reauthenticate", "change_password", "manage_email"),
    *("change_sign_in_method",),
    *("provider_callback", "webauthn_login", "account", "partner", "oauth"),
    *("oauth_assistant", "oauth_assistant_player"),
    *("token_exchange", "token_exchange_client"),
    *("assistant_reads", "assistant_search"),
    *("embed_card", "status_email", "status_webhooks", "status_network"),
    *("status_ratings", "list_listed_organizers", "player_search", "rankings"),
    *("linked_apps", "linked_app_removal"),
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
    *("invalid_target", "unauthorized_client", "unsupported_grant_type", "other"),
)
_EXCHANGE_REASONS: Final = (
    *("invalid_request", "invalid_subject_token"),
    *("unsupported_grant_type", "other"),
)
# What was wrong with a URL, never the URL.
_URL_REASONS: Final = (
    *("syntax", "scheme", "credentials", "port", "host", "ip_literal_form"),
    *("address", "dns", "other"),
)
# What an Audit Event says was done, never by whom or to what (#814). A new
# action needs its name here: read OD6 to OD8 first, and think of the five that
# are left out.
_AUDIT_ACTIONS: Final = (
    *("rating.change", "match.confirm", "match.trial_record", "match.dispute"),
    *("match.dispute_withdraw", "match.void", "match.expire", "match.void_dispute"),
    *("match.void_dispute_withdraw", "match.void_dispute_outcome"),
    *("match.void_dispute_expire", "dispute.outcome", "match.flag_resolve"),
    *("match.vouch", "match.bulk_void", "match.bulk_release", "results_file.create"),
    *("mfa.change", "password.change", "social.connect", "social.disconnect"),
    *("data_export.request", "data_export.download", "privacy.change"),
    *("player.profile_change", "player.picture_set", "player.picture_remove"),
    *("event.create", "event.change", "event.delete", "organizer.trial_end"),
    *("organizer.create", "organizer.change"),
    *("organizer.close", "organizer_invite.create"),
    *("organizer_invite.cancel", "club_invite.cancel"),
    *("organizer_verification_request.create", "organizer_verification_request.change"),
    *("organizer_member.add", "organizer_member.change", "organizer_member.remove"),
    *("club.create", "club.change", "club.picture_set", "club.picture_remove"),
    *("club_invite.create", "club_role.add", "club_role.change", "club_role.remove"),
    *("club_organizer_grant.add", "club_organizer_grant.change"),
    *("club_organizer_grant.remove", "oauth_app.register", "oauth_app.request"),
    *("oauth_app.approve", "oauth_app.reject", "oauth_app.revoke", "oauth_app.suspend"),
    *("oauth_app.unsuspend", "oauth_app.scope_set", "oauth_app.linking_approve"),
    *("oauth_app.assistant", "oauth_app.client_document"),
    *("oauth_app.linking_withdraw", "oauth_app.direct_approve"),
    *("oauth_app.direct_withdraw", "oauth_app.direct_trial_end"),
    *("oauth_link.authorize", "oauth_link.revoke", "oauth_link.end"),
    "oauth_app.secret_rotate",
    *("oauth_app.secret_revoke", "oauth_app.card_origins"),
    *("mcp_secret.rotate", "mcp_secret.revoke"),
    *("organizer_application_grant.add", "organizer_application_grant.change"),
    *("organizer_application_grant.remove", "club_application_grant.add"),
    *("club_application_grant.change", "club_application_grant.remove"),
    *("platform_player_link.create", "platform_player_link.confirm"),
    *("platform_player_link.remove", "platform_player_link.supersede"),
    *("webhook.create", "webhook.update", "webhook.disable", "webhook.delete"),
    *("webhook.secret_rotate", "organizer.verify", "organizer.unverify"),
    *("organizer_verification_request.close", "organizer_verification_request.check"),
    *("organizer_verification_request.question", "organizer_rereview.open"),
    *("organizer_rereview.flags", "organizer_rereview.close"),
    *("organizer_report.create", "organizer_report.close"),
    *("player.picture_block", "picture_report.create", "picture_report.close"),
    *("club.rename", "club.take_down", "club.put_back", "club_report.create"),
    *("club_report.close", "club.picture_block", "club_picture_report.create"),
    *("club_picture_report.close", "application_review.open"),
    *("application_review.close", "admin.add", "admin.change", "admin.delete"),
    *("admin.action", "rating.edit", "match.edit", "engine_dataset.export"),
    *("evaluation.export", "player.personal_data_view"),
)
# Each queue, with the permission of the admin list that its items are in.
_REVIEW_QUEUES: Final = {
    "verification_requests": "clubs.view_organizerverificationrequest",
    "moderator_questions": "clubs.view_organizerverificationrequest",
    "rereviews": "clubs.view_organizerrereview",
    "app_reviews": "partners.view_applicationreview",
    "organizer_reports": "clubs.view_organizerreport",
    "picture_reports": "players.view_picturereport",
    "club_reports": "clubs.view_clubreport",
    "club_picture_reports": "clubs.view_clubpicturereport",
}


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
            "exchange_callers": "One total, never who called or from where.",
            "token_exchanges": "One total of OPEN's own server, never whose token.",
            "api_tokens": "One total, never whose token it was or where from.",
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
    "security_token_exchanges_by_reason": ReviewedMetric(
        seen_by=SUPERUSERS,
        why="What was wrong with the request, never whose token it had.",
        labels=_EXCHANGE_REASONS,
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
    # The rating pipeline (#812). None holds a rating (OD9).
    "rating_delay": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="A time that the public status page shows too. It names no match.",
    ),
    "rating_waits": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="How many live updates waited how long, in fixed ranges (OD30). All "
        "staff see how often that task ran (OD26). It names no match.",
        labels=_WAITS,
    ),
    "live_updates_refused": ReviewedMetric(
        seen_by="matches.view_match",
        why="A total of matches by the day (OD8), never which or why.",
    ),
    "replay_requests_waiting": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="One total of the work that waits, never by reason, because a "
        "reason can be a dispute or a hold.",
    ),
    "unrated_matches": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="A total by the hour (OD8), which OD26 lets all staff see. Not stored "
        "while nothing is rated under the loaded parameters, when it would tell the "
        "total of counted matches.",
    ),
    "oldest_unrated_age": ReviewedMetric(
        seen_by=ALL_STAFF, why="An age by the hour. It names no match."
    ),
    "engine_snapshot_size": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="The size of the whole snapshot, rounded up to 100 KB. The exact size "
        "would tell how many players were rated for the first time.",
    ),
    "provisional_ratings": ReviewedMetric(
        seen_by=ALL_STAFF,
        why="Daily totals in singles and in doubles only (OD6, OD8), which OD26 "
        "lets all staff see.",
        labels=("singles", "doubles"),
    ),
    "settled_ratings": ReviewedMetric(
        seen_by="players.view_player",
        why="Daily totals in singles and in doubles only (OD6, OD8, OD26).",
        labels=("singles", "doubles"),
    ),
    "counted_matches": ReviewedMetric(
        seen_by="matches.view_match", why="One daily total (OD26)."
    ),
    "players_total": ReviewedMetric(
        seen_by="players.view_player",
        why="One weekly total. A daily one would show the day that somebody "
        "joined or left (OD8).",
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
    # Only for who may read the events themselves, by whole days that have ended
    # (OD8). Nothing but the action and the time is read (OD7).
    "audit_events": ReviewedMetric(
        seen_by="audit.view_auditevent",
        why="Totals of seven wide groups. The five actions that tell of children, "
        "sessions, or Accounts that come and go are in none of them.",
        labels=(
            *("matches", "accounts", "organizers", "partner_apps", "webhooks"),
            *("moderation", "staff"),
        ),
    ),
    "audit_actions": ReviewedMetric(
        seen_by="audit.view_auditevent",
        why="How often each thing was done on a day, never by whom or to what. "
        "Who sees it may open each of the events in the admin.",
        labels=_AUDIT_ACTIONS,
    ),
    # Each number has the permission of the list that shows the items themselves.
    # Hourly at the finest, because the time of a report could tell who sent it
    # (OD8).
    **{
        f"{queue}_{name}": ReviewedMetric(seen_by=seen_by, why=why)
        for queue, seen_by in _REVIEW_QUEUES.items()
        for name, why in {
            "waiting": "How many items wait, never which ones.",
            "oldest_age": "How long the oldest has waited, never which it is.",
            "closed": "A total of 30 days, never by moderator.",
            "close_time": "A median of at least 5 items, so it describes no "
            "single item and no moderator.",
        }.items()
    },
    "moderator_questions_overdue": ReviewedMetric(
        seen_by="clubs.view_organizerverificationrequest",
        why="How many questions are past the time limit, never whose.",
    ),
    # Totals of records (#815). What an Account deletion moves, up or down, is
    # weekly, or the difference between two days would show when somebody left
    # (OD8). The data exports that wait are the one exception.
    "accounts_total": ReviewedMetric(
        seen_by="accounts.view_user",
        why="One total by week. It never says who came back or was active (OD4).",
    ),
    "new_accounts": ReviewedMetric(
        seen_by="accounts.view_user",
        why="One total of a whole week. Who sees it can open each Account and "
        "see when it joined.",
    ),
    "account_deletions": ReviewedMetric(
        seen_by="accounts.view_user",
        why="One total of a whole week, from the action and the time of Audit "
        "Events (OD7). It holds the removals of children too, so that nobody can "
        "work them out from the other totals, and no label tells them apart.",
    ),
    "linked_apps_total": ReviewedMetric(
        seen_by="partners.view_partnerapplication",
        why="One total of all apps by week, never by app or player.",
    ),
    "profile_pictures_total": ReviewedMetric(
        seen_by="players.view_player",
        why="One total by week, never whose.",
    ),
    "organizers_total": ReviewedMetric(
        seen_by="clubs.view_organizer",
        why="Totals by state, never which Organizer.",
        labels=("verified", "in_trial", "unverified", "closed"),
    ),
    "clubs_total": ReviewedMetric(
        seen_by="clubs.view_club", why="One total, never by place."
    ),
    "events_total": ReviewedMetric(
        seen_by="events.view_event", why="One total, never by Organizer or place."
    ),
    "partner_apps_total": ReviewedMetric(
        seen_by="partners.view_partnerapplication",
        why="Totals by state and week, never which app.",
        labels=("not_requested", "requested", "approved", "suspended", "revoked"),
    ),
    "webhook_endpoints_total": ReviewedMetric(
        seen_by="webhooks.view_webhookendpoint",
        why="One total, never by app. The records have no admin page, so their own "
        "view permission guards it.",
    ),
    "pictures_to_delete": ReviewedMetric(
        seen_by="players.view_player",
        why="One total by week of the pictures of players and of Clubs, never whose.",
    ),
    "data_exports_waiting": ReviewedMetric(
        seen_by="accounts.view_user",
        why="How many wait, never whose. Hourly, to show a stuck build: a deletion "
        "moves it only while a build waits (OD8, as amended).",
    ),
    "oldest_data_export_age": ReviewedMetric(
        seen_by="accounts.view_user",
        why="How long the oldest has waited, never whose it is.",
    ),
    # Matches, uploads, and disputes (#813). Totals of all of them, hourly or
    # daily (OD8), for who may open the list of matches (OD26). None is split by
    # player, organizer, club, event, or application (OD3, OD6).
    **{
        name: ReviewedMetric(seen_by="matches.view_match", why=why, labels=labels)
        for name, why, labels in (
            (
                "matches_recorded",
                "How many came in on a day by kind of source, never from whom.",
                _MATCH_KINDS,
            ),
            (
                "counted_matches_by_source",
                "The parts of the daily total of counted matches.",
                _MATCH_KINDS,
            ),
            (
                "match_confirm_times",
                "How many matches took how long, in wide ranges (OD30). The page "
                "shows no time for fewer than 5 matches, which could describe one.",
                _CONFIRM_TIMES,
            ),
            (
                "unusual_flags",
                "The names of the rules, never which match or sender.",
                (
                    *("first_matches", "large_batch", "daily_volume"),
                    *("player_daily_matches", "same_scores"),
                ),
            ),
            (
                "results_files",
                "Daily totals. They name no file and no uploader.",
                ("received", "processed", "failed"),
            ),
            (
                "results_file_errors",
                "Fixed codes. One that is not in the code counts as other.",
                (
                    *("not_utf8", "malformed", "bad_header", "no_rows"),
                    *("too_many_rows", "expired", "voided", "other"),
                ),
            ),
            (
                "results_file_rows",
                "Totals of the rows, counted in the database. No report is read.",
                ("recorded", "duplicate", "failed"),
            ),
            (
                "results_file_times",
                "How long OPEN's own work took, in fixed ranges (OD30).",
                _WAITS,
            ),
            ("bulk_voids_finished", "One daily total, never whose matches.", ("",)),
            (
                "matches_by_state",
                "Totals of the whole ledger.",
                ("pending", "confirmed", "voided"),
            ),
            ("open_disputes", "One total by the hour, never who disputes.", ("",)),
            ("oldest_dispute_age", "An age by the hour. It names no match.", ("",)),
            ("held_matches", "One total by the hour, never which ones.", ("",)),
            ("oldest_hold_age", "An age by the hour. It names no match.", ("",)),
            ("open_void_disputes", "One total by the hour, never who.", ("",)),
            (
                "oldest_void_dispute_age",
                "An age by the hour. It names no match.",
                ("",),
            ),
            (
                "bulk_voids_open",
                "Totals of OPEN's own work, never the typed reason or by whom.",
                ("running", "late"),
            ),
            (
                "matches_recorded_by_hour",
                "When matches were recorded, for OPEN as a whole. Never when or "
                "where one was played.",
                ("",),
            ),
        )
    },
    # Emails, pushes, and webhooks (#811). Totals of OPEN by the hour or the day
    # (OD8), never of a recipient (OD4). No partner app and no endpoint is named or
    # split out (OD3), and test events of a sandbox are in none.
    **{
        name: ReviewedMetric(seen_by=ALL_STAFF, why=why, labels=labels)
        for name, why, labels in (
            (
                "emails_ended",
                "One total of all emails by how they ended, never by group, which "
                "would follow the sign-ups (OD32).",
                ("sent", "retried", "failed"),
            ),
            (
                "email_send_waits",
                "How many sent emails waited how long, in fixed ranges (OD30), all "
                "groups together.",
                _WAITS,
            ),
            (
                "emails_counted_today",
                "One total of all emails of the day so far, never by group.",
                ("",),
            ),
            (
                "pushes_ended",
                "Totals of all pushes, never by device, player, or push service.",
                ("sent", "retried", "failed", "expired"),
            ),
            (
                "webhook_tries",
                "Totals of all partners by fixed kinds of result. It holds no "
                "status code and no type of event, which would tell of matches.",
                (
                    *("delivered", "refused", "rate_limited", "server_error"),
                    *("timeout", "tls", "connection", "protocol", "dns"),
                    *("blocked", "interrupted"),
                ),
            ),
            (
                "webhook_try_times",
                "How many answers took how long, in fixed ranges (OD30), all "
                "partners together.",
                _SERVICE_TIMES,
            ),
            ("webhook_retries", "One total of all partners.", ("",)),
            (
                "webhook_events_lost",
                "Totals of all partners by why, never which event.",
                ("failed", "expired"),
            ),
            (
                "webhook_events_waiting",
                "One total by the hour of all types of event. A deletion may lower "
                "it, but so does each delivery, so it tells of no person (OD8).",
                ("",),
            ),
            (
                "oldest_webhook_wait",
                "The longest time without a try or a rest, by the rule of the public "
                "status, never which event it is.",
                ("",),
            ),
            (
                "oldest_due_webhook_event",
                "How long ago the oldest one was due, by the hour, never which event "
                "it is or at whose endpoint.",
                ("",),
            ),
            (
                "webhook_endpoints_in_trouble",
                "How many rest or fail now, never whose. Without the number of the "
                "others it does not tell how many endpoints there are.",
                ("resting", "failing"),
            ),
        )
    },
    "emails_by_group": ReviewedMetric(
        seen_by="accounts.view_user",
        why="Four wide groups by the day. The account emails follow the sign-ups, so "
        "OD32 asks for this permission and no finer time.",
        labels=tuple(
            f"{group}.{end}"
            for group in ("account", "match", "organizer", "other")
            for end in ("sent", "retried", "failed")
        ),
    ),
    "webhook_endpoints_turned_off": ReviewedMetric(
        seen_by="webhooks.view_webhookendpoint",
        why="One daily total, never whose. It shows on which day OPEN turned one off, "
        "which the Audit Events guard too.",
    ),
    "webhook_endpoints_on": ReviewedMetric(
        seen_by="webhooks.view_webhookendpoint",
        why="One daily total. With the open numbers it tells how many endpoints "
        "there are, so it has the permission of that total.",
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
    ("activity", "System events"): "Releases, engine versions, and totals of "
    "replays. Bulk voids and webhook endpoints turned off come from Audit "
    "Events, so they need that permission, and show a day and a total only.",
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
    ("delivery", "Webhook events waiting"): "One total by the hour, and how long ago "
    "the oldest one was due. It names no event.",
    ("delivery", "Webhook endpoints"): "How many fail or rest, never whose, and "
    "nothing on how many others there are.",
    ("delivery", "Email budget"): "One total of all emails of the day by the hour, "
    "against the settings of the budget. It says nothing of the groups (OD32).",
    ("delivery", "Webhook tries"): "Totals of all partners by fixed kinds of result. "
    "The links to the list show only to who may open it, and none of them names an "
    "app or an endpoint.",
    ("services", "Services now"): "Fixed names and texts, whether each service "
    "works, and the time of its last success. The breached password check shows "
    "only whether it works (OD32), and push names no service.",
    ("ratings", "Latest rating change"): "A time. It names no player.",
    ("ratings", "Unrated matches"): "A total and an age by the hour, which all "
    "staff may see (OD26). It names no match, and shows no number while that would "
    "tell the total of counted matches.",
    ("ratings", "Provisional ratings"): "Totals in singles and in doubles only, "
    "which all staff may see (OD6, OD26).",
    ("ratings", "Engine snapshot"): "Its size, rounded up to 100 KB, and the "
    "time of its last change (OD9), never what it holds.",
    ("ratings", "Replay requests waiting"): "One total of work that waits, never "
    "by reason.",
    ("ratings", "Last percentile refresh"): "A time that a scheduled task writes.",
    ("ratings", "Replays"): "Times, versions, and config fingerprints (OD9). How "
    "many matches a replay read, and why it ran, are not in it.",
    ("ratings", "Replay run time"): "The run time of a replay, which OD9 allows.",
    (
        "ratings",
        "When to redesign rating updates (#703)",
    ): "The run time of a task, and whether ratings are late, as on the public "
    "status page. The totals of players and of counted matches each show only with "
    "their own permission (OD26), and nothing says that one is missing.",
}
