"""Web push tasks (issue #369, ADR 0075), on the webhooks queue."""

from celery import shared_task


@shared_task(name="apps.notifications.tasks.send_push")
def send_push(notification_ids: list[int]) -> None:
    """Send the pushes for ``notification_ids``."""
