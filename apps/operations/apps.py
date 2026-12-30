from typing import Any

from django.apps import AppConfig
from django.core.signals import request_finished, request_started

from config import security_counts


def _begin_counting(**kwargs: Any) -> None:
    security_counts.begin()


def _finish_counting(**kwargs: Any) -> None:
    security_counts.finish()


class OperationsConfig(AppConfig):
    name = "apps.operations"
    label = "operations"
    verbose_name = "Operations samples"

    def ready(self) -> None:
        # Registers the metrics.
        from apps.operations import collectors  # noqa: F401

        # What a request refused is written after its answer was sent (#816).
        request_started.connect(_begin_counting, dispatch_uid="security_counts.begin")
        request_finished.connect(
            _finish_counting, dispatch_uid="security_counts.finish"
        )
