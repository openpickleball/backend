"""What a person has reviewed on the Operations dashboard (#818, ADR 0165).

``test_dashboard_privacy.py`` compares both lists with the code. A new
metric, a new label, a change of who may see a metric, and a new part for
all staff each fail there until they have an entry here. Read the rules of
ADR 0165 first (OD1 to OD10, OD26, OD32), then write why the entry follows
them. Never add an entry only to make the test pass.
"""

from dataclasses import dataclass
from typing import Final

from apps.operations.registry import ALL_STAFF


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
}

# Each fact and section that all staff see, by its tab and its title. One
# behind a permission needs no entry, and a chart follows its metric.
REVIEWED_OPEN_PARTS: Final = {
    ("tasks", "Last worker heartbeat"): "A time that a scheduled task writes.",
    ("tasks", "Queues"): "Queue names from the settings, with totals of tasks.",
    ("data-stores", "Postgres"): "Fixed text.",
    ("data-stores", "Valkey"): "Whether it answers. It names no host.",
    ("delivery", "Emails waiting"): "One total, never split by kind (OD32).",
    ("delivery", "Oldest email"): "A time, not what the email is or for whom.",
    ("delivery", "Emails"): "On time or late, as on the public status page.",
    ("delivery", "Webhook events"): "On time or late, as on the public status page.",
    ("ratings", "Latest rating change"): "A time. It names no player.",
    ("ratings", "Oldest unrated match"): "A time. It names no match.",
    ("ratings", "Provisional ratings"): "Totals in singles and in doubles only, "
    "which all staff may see (OD6, OD26).",
    ("ratings", "Replays"): "Times, versions, and config fingerprints (OD9).",
}
