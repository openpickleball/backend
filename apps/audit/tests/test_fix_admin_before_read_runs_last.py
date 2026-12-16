"""The admin's locked before read runs after every other ``pre_save``
receiver (#630 review).

``_capture_before_write`` locks the saved row. Run ahead of another
receiver that takes a lock of its own (django_celery_beat's
``PeriodicTasks.changed`` locks its one row), it would take the saved row
first and invert the order a concurrent delete takes them in. Run last,
its lock is the one the save's own UPDATE takes next. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib import admin
from django.db.models import Model
from django.db.models.signals import pre_save
from django_celery_beat.models import PeriodicTask

from apps.audit.admin_audit import _capture_before_write


def _sync_receivers(model: type[Model]) -> list[Any]:
    sync, _async = pre_save._live_receivers(model)
    return list(sync)


@pytest.mark.parametrize(
    "model",
    # PeriodicTask by name, and every registered model once.
    list(
        dict.fromkeys(
            [
                PeriodicTask,
                *sorted(admin.site._registry, key=lambda model: model._meta.label),
            ]
        )
    ),
    ids=lambda model: model._meta.label,
)
def test_the_before_read_is_the_last_pre_save_receiver(model: type[Model]) -> None:
    receivers = _sync_receivers(model)

    assert receivers[-1] is _capture_before_write
